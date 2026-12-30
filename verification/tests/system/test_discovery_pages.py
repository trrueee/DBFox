"""Access the registered tools against changing inventories, without reading source rows."""
import json
import subprocess
import sys
from threading import Event
from types import SimpleNamespace

import pytest

from dbfox_dlc_api import ToolInputError
from engine.agent.resource_refs import ProjectResourceDescriptor
from engine.pi_host import program_data
from engine.pi_host.compute import dbfox
from engine.tools.materialization import materialize_tools
from engine.tools.runtime.observation import safe_observation_facts
from verification.tests.system.test_catalog_knowledge import Catalog, definition
from verification.tests.system.test_dbfox_data_domain_model import _invoke

pytest_plugins = ["verification.tests.system.test_catalog_search", "verification.tests.system.test_schema_discover"]


def test_ranked_pages_and_knowledge_fence(tmp_path):
    source = Catalog(tmp_path, "CREATE TABLE incoming(ref TEXT PRIMARY KEY, fee INTEGER);" + "".join(
        f"CREATE TABLE t{i:03}(ref TEXT);" for i in range(43)), "incoming")
    options = {"queries": ["ref"], "limit_per_query": 7}
    page = source.call("schema_search", **options)
    cursor = page["continuations"][0]["cursor"]
    names = []
    while True:
        assert safe_observation_facts(page) == page
        names.extend(c["table_name"] for c in page["candidates"])
        if not page.get("continuations"):
            break
        page = source.call("schema_search", **options, cursor=page["continuations"][0]["cursor"])
    assert names == ["incoming"] + [f"t{i:03}" for i in range(43)]
    with pytest.raises(ToolInputError):
        source.call("schema_search", queries=["fee"], cursor=cursor)
    source.publish(definition())
    with pytest.raises(ToolInputError):
        source.call("schema_search", **options, cursor=cursor)
    for i in range(6):
        source.publish({**definition(), "aliases": [f"test{i}"]}, term=f"basis{i}")
    hint = source.search()[0]["confirmed_match"]
    note = source.inspect(column_terms=[], knowledge_term=hint["term"])["catalog_knowledge"]["items"][0]
    assert note["revision"] == hint["revision"] and note["definition"]["unit"] == "分"
    assert "meaning" not in hint


def test_projection_over_wide_live_table(tmp_path):
    fields = ",".join(f"measurement_{i} INTEGER" for i in range(350))
    source = Catalog(tmp_path, f"CREATE TABLE samples(ref TEXT PRIMARY KEY, {fields}, finalReading REAL)", "samples")
    focused = source.inspect(column_terms=["final_reading"])["inspections"][0]
    assert focused["column_scope"]["total"] == 352
    assert focused["column_scope"]["omitted_by_filter"] == 351
    keys_only = source.inspect(column_terms=[])["inspections"][0]
    assert keys_only["column_scope"]["omitted_by_filter"] == 352
    assert "Omit column_terms" in keys_only["column_scope"]["scope_note"]
    with pytest.raises(ToolInputError, match="schema_list"):
        source.call("schema_inspect", targets=["unknown_table"])
    assert [c["name"] for c in focused["details"]["columns"]] == ["finalReading"]
    assert focused["details"]["primary_key"] == ["ref"]
    page = source.inspect(column_terms=["measurement"])["inspections"][0]
    with pytest.raises(ToolInputError):
        source.inspect(column_terms=["finalReading"], cursor=page["next_cursor"])


def test_late_comment_link_and_match_context(catalog):
    _, _, _, search, refresh = catalog
    refresh(
        dict(table_name="stations", columns=[dict(column_name="id", data_type="INTEGER", is_primary_key=True)]),
        dict(table_name="observations", columns=[
            *[dict(column_name=f"m{i}", data_type="REAL") for i in range(300)],
            dict(column_name="x85", column_comment="stationID", data_type="INT")]),
    )
    output = search("stations", "stationID")
    hit = next(c for c in output.candidates if c["column_name"] == "x85")
    assert hit["column_comment"] == "stationID" and hit["data_type"] == "INT"
    path = output.join_paths[0]
    assert path["evidence"] == "column_comment" and not path["verified"]
    assert path["steps"][0]["columns"] == [["x85", "id"]]


def test_reviewed_roles_in_one_catalog(tmp_path):
    source = Catalog(tmp_path, "CREATE TABLE incoming(ref TEXT PRIMARY KEY, fee INTEGER);"
                     "CREATE TABLE archived(x TEXT PRIMARY KEY, y INTEGER)", "incoming")
    source.publish(definition())
    tables = _invoke(source.snapshot, "catalog.tables", "ours", {"database_id": source.db})
    source.scope["table_id"] = next(t.table_id for t in tables.tables if t.table_name == "archived")
    source.publish({**definition(), "fields": {"payment_id": "x", "amount": "y"},
                    "keys": ["x"], "unit": "元"}, term="archive")
    names = ["incoming", "archived"]
    result = source.call("schema_search", queries=names)
    link, = result["join_paths"]
    assert link["evidence"] == "reviewed_key_roles" and not link["verified"]
    assert link["ambiguous"] and link["steps"][0]["check_differences"] == ["unit"]
    source.review("withdraw", 2, term="archive")
    assert not source.call("schema_search", queries=names).get("join_paths")


@pytest.fixture
def command_sources(sources, tmp_path, monkeypatch):
    snapshot, registry, _, descriptors = sources
    active = materialize_tools(registry, execution_mode="agent_autonomous_read")
    runtime = SimpleNamespace(tools=snapshot.tools, resource_resolvers=snapshot.resource_resolvers,
                              active_dlcs=[SimpleNamespace(dlc_id=k, builtin=True)
                                           for k in ("dbfox.data", "dbfox.workspace")])
    host = SimpleNamespace(closed=Event(), control=SimpleNamespace(is_cancel_requested=lambda: False))
    channel = program_data.ProgramData(SimpleNamespace(snapshot=runtime), host, "run", active)
    root = ProjectResourceDescriptor(kind=program_data.WORKSPACE, name="project",
                                     id="project-workbook", version="1").to_scope_ref()
    channel.resources = lambda: (root, {d.id: d for d in descriptors})
    channel.resolvers[program_data.WORKSPACE] = lambda ref: SimpleNamespace(root=tmp_path)
    monkeypatch.setattr(program_data, "confirm", lambda *args, **kwargs: True)
    ids = [d.id for d in descriptors[:2]]
    try:
        grant = channel.open(dict(root=str(tmp_path), generation="1", command="python", sources=ids))
        monkeypatch.setenv("DBFOX_DATA_CHANNEL", grant["DBFOX_DATA_CHANNEL"])
        yield ids, descriptors[2].id
    finally:
        channel.close()


def test_command_scoped_discovery(command_sources):
    ids, denied = command_sources
    result = dbfox.discover(ids, ["latitude", "rainfall"])
    assert result["cross_source_paths"][0]["steps"][0]["columns"] == [["station_id", "id"]]
    assert "internal_notes" not in str(result)
    for key in ids:
        page = dbfox.tables(key)
        assert dbfox.overview(key)["catalog_revision"] == page["catalog_revision"]
        table = page["tables"][0]["table_name"]
        assert next(dbfox.iter_search(key, table))["table_name"] == table
        view = dbfox.inspect(key, table, column_terms=[])["inspections"][0]
        assert view["column_scope"]["matched"] == 0
    with pytest.raises(RuntimeError):
        dbfox.search(denied, "rainfall")


def test_cli_search_without_prior_source_name(command_sources):
    ids, denied = command_sources
    output = subprocess.check_output([sys.executable, "-I", dbfox.__file__, "search", "rainfall",
                                      "--distinct-tables"])
    pages = json.loads(output)
    assert {p["id"] for p in pages} == set(ids) and denied not in output.decode()
    assert [hit["table_name"] for p in pages for hit in p["candidates"]] == ["readings"]


def test_confirmed_alias_pages_with_ties(tmp_path):
    source = Catalog(tmp_path, "".join(f"CREATE TABLE a{i}(ref TEXT PRIMARY KEY, fee INTEGER);"
                                      for i in range(4)), "a0")
    tables = _invoke(source.snapshot, "catalog.tables", "ours", {"database_id": source.db})
    for table in tables.tables:
        source.scope["table_id"] = table.table_id
        source.publish(definition())
    first = source.call("schema_search", queries=["实际收款"], limit_per_query=2)
    second = source.call("schema_search", queries=["实际收款"], cursor=first["continuations"][0]["cursor"])
    assert [h["table_name"] for h in first["candidates"] + second["candidates"]] == ["a0", "a1", "a2", "a3"]


def test_preview_explains_unresolved_projection(tmp_path):
    source = Catalog(tmp_path, "CREATE TABLE incoming(ref TEXT, fee INTEGER);", "incoming")
    with pytest.raises(ToolInputError, match="Unknown column a.fee"):
        source.call("query_data", sql="SELECT a.fee FROM (SELECT ref FROM incoming) a")
    with pytest.raises(ToolInputError, match="(?i)function unavailable_measure is unavailable"):
        source.call("query_data", sql="SELECT unavailable_measure(fee) FROM incoming")
    with pytest.raises(ToolInputError, match="projection_mismatch.*2, 1"):
        source.call("query_data", sql="SELECT ref, fee FROM incoming UNION ALL SELECT ref FROM incoming")
    with pytest.raises(ToolInputError, match="explicitly"):
        source.call("query_data", sql="SELECT * FROM incoming LIMIT 1")
