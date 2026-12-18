from contextlib import closing
import sqlite3

import pytest
from pydantic import ValidationError

from dbfox_dlc_api import ToolInputError
from engine.runtime_composition import build_attempt_resource_resolver, build_product_tool_registry
from engine.tools.runtime import ToolRunContext
from engine.tools.runtime.resource_authority import bind_tool_invocation_resources
from engine.tools.runtime.observation import safe_observation_facts
from verification.tests.system.test_dbfox_data_domain_model import _data_tool, _invoke, _snapshot
from verification.tests.system.test_workbook_analysis import prepared


@pytest.fixture
def sources(tmp_path):
    _, snapshot = _snapshot(tmp_path)
    for label, ddl in [
        ("directory", "CREATE TABLE stations(id INTEGER PRIMARY KEY, latitude REAL)"),
        ("monitor", "CREATE TABLE readings(station_id INTEGER, rainfall REAL)"),
        ("unrelated", "CREATE TABLE internal_notes(station_id INTEGER, rainfall REAL)"),
    ]:
        path = tmp_path / (label + ".sqlite")
        with closing(sqlite3.connect(path)) as db:
            db.execute(ddl)
        database = _invoke(snapshot, "profiles.create", "project-workbook", {
            "name": label, "provider": "sqlite", "is_read_only": True, "initial_database_name": str(path),
        }).databases[0]
        _invoke(snapshot, "catalog.refresh", "project-workbook", {"database_id": database.id})
    registry = build_product_tool_registry(snapshot)
    tool = _data_tool(registry, "schema_discover")
    descriptors = tuple(snapshot.resource_providers[0](None, "project-workbook"))
    return snapshot, registry, tool, descriptors


def test_selected_only_and_refresh_during_search(sources, monkeypatch):
    snapshot, _, tool, descriptors = sources
    ids = [d.id for d in descriptors[:2]]
    args = {"database_ids": ids, "queries": ["latitude", "rainfall", "absentzz"]}
    for bad in ([], ids[:1], [ids[0], ids[0]]):
        with pytest.raises(ValidationError):
            tool.input_model.model_validate({**args, "database_ids": bad})
    for bad in ([], [ids[0], "missing"], [ids[0], ids[0]], [ids[0], None]):
        with pytest.raises(ToolInputError):
            bind_tool_invocation_resources(tool, {"database_ids": bad}, discovered=descriptors)
    refs = bind_tool_invocation_resources(tool, args, discovered=descriptors)
    assert [r.id for r in refs] == ids
    ctx = ToolRunContext.for_invocation(
        request=None, tool_name=tool.name, invocation_id="cross", idempotency_key="cross",
        scope_refs=refs, resources=build_attempt_resource_resolver(snapshot=snapshot).resolve(refs),
    )
    request = tool.input_model.model_validate(args)
    result = tool.run(request, ctx)
    assert result.unmatched_queries == ["absentzz"]
    assert [s["database_id"] for s in result.sources] == ids
    assert "internal_notes" not in result.model_dump_json()
    assert safe_observation_facts(result.model_dump()) == result.model_dump()
    link, = result.cross_source_paths
    assert not link["verified"] and link["steps"][0]["columns"] == [["station_id", "id"]]
    broad = tool.run(tool.input_model.model_validate(
        {"database_ids": ids, "queries": ["rainfalls", "station_latitude"], "distinct_tables": True}), ctx)
    variants = [hit["term_variants"] for source in broad.sources for hit in source["matches"]
                if hit["query"] == 0]
    assert variants == [{"rainfalls": "rainfall"}]
    assert not broad.unmatched_queries and "internal_notes" not in broad.model_dump_json()
    assert safe_observation_facts(broad.model_dump()) == broad.model_dump()
    original = tool._store.search_catalog

    def race(uid, *params, **kwargs):
        if uid == ids[1]:
            _invoke(snapshot, "catalog.refresh", "project-workbook", {"database_id": ids[0]})
        return original(uid, *params, **kwargs)

    monkeypatch.setattr(tool._store, "search_catalog", race)
    with pytest.raises(ToolInputError, match="changed"):
        tool.run(request, ctx)


def test_prepared_file_with_database(sources):
    snapshot, registry, tool, descriptors = sources
    file = prepared((snapshot, registry))
    ref = descriptors[0].to_scope_ref()
    other = ref.model_copy(update={"id": file.id, "version": file.scope_version})
    resources = build_attempt_resource_resolver(snapshot=snapshot).resolve((ref,))
    ctx = ToolRunContext.for_invocation(
        request=None, tool_name=tool.name, invocation_id="cross", idempotency_key="cross",
        scope_refs=(ref, other), resources={**resources, other.canonical(): file},
    )
    results = tool.run(tool.input_model.model_validate({
        "database_ids": [ref.id, other.id], "queries": ["latitude", "__source_row"],
    }), ctx)
    assert results.sources[1]["matches"][0]["column_name"] == "__source_row"
    assert results.sources[1]["dialect"] == "duckdb"


def test_reviewed_roles_link_unrelated_names_until_withdrawal(tmp_path):
    _, snapshot = _snapshot(tmp_path)
    ids = []
    for table, key, unit in (("sensor_a", "opaque", "mm"), ("station_b", "external", "cm")):
        path = tmp_path / (table + ".sqlite")
        with closing(sqlite3.connect(path)) as db:
            db.execute(f"CREATE TABLE {table}({key} TEXT)")
        uid = _invoke(snapshot, "profiles.create", "lab", {
            "name": table, "provider": "sqlite", "initial_database_name": str(path),
        }).databases[0].id
        ids.append(uid)
        overview = _invoke(snapshot, "catalog.refresh", "lab", {"database_id": uid})
        listing = _invoke(snapshot, "catalog.tables", "lab", {"database_id": uid})
        ref = next(d.to_scope_ref() for d in snapshot.resource_providers[0](None, "lab") if d.id == uid)
        target = dict(database_id=uid, table_id=listing.tables[0].table_id, catalog_revision=overview.catalog_revision,
                      resource_version=ref.version, term="sampling point")
        _invoke(snapshot, "catalog.review", "lab", dict(**target, action="propose", expected_revision=0,
            definition=dict(entity="project:sensor", grain="site", meaning="rain gauge", keys=[key],
                            fields={"site": key}, applies_when="active", time_basis="UTC", unit=unit,
                            source_id="lab.1")))
        _invoke(snapshot, "catalog.review", "lab", dict(**target, action="confirm", expected_revision=1,
                                                          share_with_agent=True))
    refs = tuple(d.to_scope_ref() for d in snapshot.resource_providers[0](None, "lab"))
    tool = _data_tool(build_product_tool_registry(snapshot), "schema_discover")
    ctx = ToolRunContext.for_invocation(
        request=None, tool_name=tool.name, invocation_id="cross", idempotency_key="cross",
        scope_refs=refs, resources=build_attempt_resource_resolver(snapshot=snapshot).resolve(refs),
    )
    request = tool.input_model.model_validate({"database_ids": ids, "queries": ["sampling point"]})
    link, = tool.run(request, ctx).cross_source_paths
    assert link["evidence"] == "reviewed_key_roles" and not link["verified"] and link["ambiguous"]
    step, = link["steps"]
    assert step["columns"] == [["opaque", "external"]] and step["check_differences"] == ["unit"]
    _invoke(snapshot, "catalog.review", "lab", dict(**target, action="withdraw", expected_revision=2))
    assert not tool.run(request, ctx).cross_source_paths
