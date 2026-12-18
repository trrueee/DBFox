"""Regression tests for the packaged Data schema_search tool and generation fences."""

from contextlib import closing
import sqlite3

import pytest

from dbfox_dlc_api import ToolInputError
from dlcs.dbfox_data.backend.inventory import SchemaInventory
from engine.runtime_composition import build_attempt_resource_resolver, build_product_tool_registry
from engine.tools.runtime import ToolRunContext
from verification.tests.system.test_dbfox_data_domain_model import _data_tool, _invoke, _snapshot


@pytest.fixture
def catalog(tmp_path):
    _, snapshot = _snapshot(tmp_path)
    tool = _data_tool(build_product_tool_registry(snapshot), "schema_search")
    source = tmp_path / "catalog.sqlite3"
    with closing(sqlite3.connect(source)) as db:
        db.execute("CREATE TABLE item (item_id INTEGER)")
    created = _invoke(snapshot, "profiles.create", "project", {
        "name": "catalog", "provider": "sqlite", "is_read_only": True,
        "initial_database_name": str(source),
    })
    uid = created.databases[0].id
    refs = tuple(d.to_scope_ref() for d in snapshot.resource_providers[0](None, "project"))
    ctx = ToolRunContext.for_invocation(
        request=None, tool_name="schema_search", invocation_id="find",
        idempotency_key="find", scope_refs=refs,
        resources=build_attempt_resource_resolver(snapshot=snapshot).resolve(refs),
    )

    def search(*queries, database_id=uid, limit=3, distinct_tables=False):
        request = tool.input_model.model_validate(
            {"database_id": database_id, "queries": list(queries), "limit_per_query": limit,
             "distinct_tables": distinct_tables}
        )
        return tool.run(request, ctx)

    def refresh(*tables):
        inventory = SchemaInventory(database_resource_id=uid, dialect="sqlite", tables=list(tables))
        tool._store.replace_catalog(inventory, expected_resource_version=refs[0].version)

    return snapshot, tool, uid, search, refresh


def test_ranks_before_limiting_and_projects_only_the_fields_that_matched(catalog):
    _, _, _, search, refresh = catalog
    assert not search("entry").candidates
    refresh(
        *[dict(table_name=f"archive{i}_event_log", comment="事件记录历史",
               columns=[{"column_name": "sensorId", "column_comment": "测点序号（历史）"}])
          for i in range(65)],
        dict(table_name="event_log", table_schema="live", comment="事件记录",
             columns=[{"column_name": "sensorId", "column_comment": "测点序号"}]),
        dict(table_name="event_log", table_schema="raw",
             columns=[{"column_name": "sensorId"}]),
    )
    result = search("event_log", "事件记录", "测点序号", "raw.event_log.sensorId", limit=1)
    assert result.catalog_revision == 1
    assert [x.returned_count for x in result.searches] == [1] * 4
    exact, table_alias, field_alias, qualified = [s.results[0] for s in result.searches]
    assert exact["name"] == "event_log"
    assert table_alias["table_name"] == "event_log"
    assert field_alias["name"] == "event_log.sensorId"
    assert field_alias["matched_fields"] == table_alias["matched_fields"] == ["comment"]
    assert field_alias["reasons"] == ["exact_comment"]
    assert qualified["schema_name"] == "raw"
    assert qualified["matched_fields"] == ["schema_name", "table_name", "column_name"]
    assert all("comment" not in row for row in result.candidates)
    match = next(row for row in result.candidates if row["type"] == "table")
    assert match["matched_queries"] == ["event_log", "事件记录"]
    assert match["matched_fields"] == ["table_name", "comment"]
    assert match["reasons"] == ["exact_name", "exact_comment"]


def test_literal_and_normalized_identifiers_do_not_treat_underscore_as_like(catalog):
    _, _, _, search, refresh = catalog
    refresh(dict(table_name="stationXid"), dict(table_name="StationID"),
            dict(table_name="station-id"), dict(table_name="station_id"))
    items = search("station_id").candidates
    assert items[0]["name"] == "station_id"
    assert {c["name"] for c in items[1:]} == {"StationID", "station-id"}
    assert all(c["reasons"] == ["normalized_name"] for c in items[1:])
    assert not search("!!%").candidates
    assert len(search(" ".join(str(i) for i in range(35))).searches[0].tokens) == 32
    assert search("station id", limit=1).returned_count == 1


def test_out_of_scope_and_pre_resolved_handle_after_rebind_and_deletion(catalog, tmp_path):
    snapshot, _, uid, search, _ = catalog
    other = _invoke(snapshot, "profiles.create", "elsewhere", {
        "name": "other", "provider": "sqlite", "initial_database_name": str(tmp_path / "b.sqlite"),
    }).databases[0]
    with pytest.raises(ToolInputError, match="not authorized"):
        search("item", database_id=other.id)
    _invoke(snapshot, "catalog.refresh", "project", {"database_id": uid})
    assert search("item").candidates
    new = tmp_path / "new.sqlite"
    with closing(sqlite3.connect(new)) as connection:
        connection.execute("CREATE TABLE different (n INTEGER)")
    _invoke(snapshot, "databases.update", "project", {
        "database_id": uid, "expected_generation": 1, "database_name": str(new), "display_name": "new",
    })
    _invoke(snapshot, "catalog.refresh", "project", {"database_id": uid})
    with pytest.raises(ToolInputError, match="version"):
        search("different")
    _invoke(snapshot, "databases.delete", "project", {"database_id": uid})
    with pytest.raises(ToolInputError, match="version"):
        search("different")


def test_refresh_during_batch_rejects_stale_output(catalog, monkeypatch):
    _, tool, _, search, refresh = catalog
    refresh(dict(table_name="old"))
    original = tool._store._rank_catalog
    calls = []

    def interleave(*args, **kwargs):
        rows = original(*args, **kwargs)
        calls.append([row["name"] for row in rows])
        if len(calls) == 1:
            refresh(dict(table_name="new"))
        return rows

    monkeypatch.setattr(tool._store, "_rank_catalog", interleave)
    with pytest.raises(ToolInputError, match="version"):
        search("old", "new")
    assert calls == [["old"], []]
    assert search("new").catalog_revision == 2
    assert not search("old").candidates


def test_distinct_tables_selects_before_limit_with_schema_and_sibling_evidence(catalog):
    _, _, _, search, refresh = catalog
    refresh(
        dict(table_name="a", columns=[dict(column_name=f"flow_{i}") for i in range(120)]),
        *[dict(table_name="measurements", table_schema=schema,
               columns=[dict(column_name="flow_rate"), dict(column_name="level")])
          for schema in ("raw", "validated")],
    )
    assert {hit["table_name"] for hit in search("flow").candidates} == {"a"}
    broad, joint = search("flow", "flow level", distinct_tables=True).searches
    assert [(r["schema_name"], r["table_name"]) for r in broad.results[1:]] == [
        ("raw", "measurements"), ("validated", "measurements")]
    assert joint.results[0]["related_columns"] == ["flow_rate"]
    assert joint.results[0]["column_name"] == "level"


def test_refresh_reuses_unchanged_postings_and_invalidates_only_changed_text(catalog):
    _, tool, _, search, refresh = catalog
    stable = dict(column_name="station_id", data_type="INTEGER")
    refresh(dict(table_name="readings", comment="historic", columns=[
        stable, dict(column_name="value", column_comment="pressure"), dict(column_name="retired")]),
        dict(table_name="removed"))
    with tool._store._connect() as db:
        db.execute("""CREATE TRIGGER preserve_station BEFORE DELETE ON catalog_docs_v1
                      WHEN OLD.column_name='station_id' BEGIN SELECT RAISE(ABORT,'unexpected reindex'); END""")
    refresh(dict(table_name="readings", comment="current", columns=[
        dict(column_name="value", column_comment="humidity"), dict(stable, data_type="BIGINT"),
        dict(column_name="quality")]))
    assert not search("historic", "pressure", "retired", "removed").candidates
    results = search("current", "humidity", "station_id", "quality")
    assert results.catalog_revision == 2
    assert [s.results[0]["name"] for s in results.searches] == [
        "readings", "readings.value", "readings.station_id", "readings.quality"]
    with tool._store._connect() as db:
        assert db.execute("SELECT count(*) FROM catalog_grams_v1").fetchone()[0] == 4
        assert db.execute("SELECT data_type FROM catalog_columns WHERE column_name='station_id'").fetchone()[0] == "BIGINT"
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
