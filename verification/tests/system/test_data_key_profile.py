"""Catalog-bound profiles must use ordinary validation and execution artifacts."""
from contextlib import closing
import importlib
import sqlite3
from types import SimpleNamespace

import duckdb
import pytest
import sqlglot
from pydantic import ValidationError
from dbfox_dlc_api import ToolInputError
from engine.agent.artifact import Artifact, ArtifactRelation, ArtifactRelationType
from engine.runtime_composition import build_attempt_resource_resolver, build_product_tool_registry
from engine.tools.runtime import ToolRunContext
from engine.tools.runtime.admission import ToolAdmissionContext
from verification.tests.system.test_dbfox_data_domain_model import _data_tool, _invoke, _snapshot


@pytest.fixture
def run_profile(tmp_path):
    path = tmp_path / "source.sqlite3"
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript("""
            CREATE TABLE "order" (a INTEGER, "customer key" TEXT);
            CREATE TABLE items (k INTEGER, userid TEXT);
            INSERT INTO "order" VALUES (1,'X'),(1,'X'),(1,'Y'),(2,'Z'),(3,NULL);
            INSERT INTO items VALUES (1,'X'),(1,'X'),(1,'X'),(2,'Z'),(3,NULL),(4,'Q');
            CREATE TABLE empty (id INTEGER);
            CREATE TABLE exact (id TEXT COLLATE BINARY);
            CREATE TABLE folded (id TEXT COLLATE NOCASE);
            INSERT INTO exact VALUES ('A'),('A'),('B');
            INSERT INTO folded VALUES ('a'),('A'),('B'),('b');
            CREATE TABLE skew (id INTEGER);
            WITH RECURSIVE seq(n) AS (VALUES (1) UNION ALL SELECT n+1 FROM seq WHERE n<100)
            INSERT INTO skew SELECT CASE WHEN n<99 THEN 1 ELSE n END FROM seq;
        """)
    _, snapshot = _snapshot(tmp_path)
    resource = _invoke(snapshot, "profiles.create", "p", {
        "name": "source", "provider": "sqlite", "initial_database_name": str(path), "is_read_only": True,
    }).databases[0]
    _invoke(snapshot, "catalog.refresh", "p", {"database_id": resource.id})
    ref = snapshot.resource_providers[0](None, "p")[0].to_scope_ref()
    resolved = build_attempt_resource_resolver(snapshot=snapshot).resolve((ref,))
    registry = build_product_tool_registry(snapshot)
    validate = _data_tool(registry, "sql_validate")
    execute = _data_tool(registry, "sql_execute_readonly")

    def run(**request):
        artifacts = {}
        def context(name):
            return ToolRunContext.for_invocation(
                request=None, tool_name=name, invocation_id="id-" + name, idempotency_key=name,
                scope_refs=(ref,), resources=resolved, artifact_loader=artifacts.get,
                artifact_relation_loader=lambda *_: (),
            )
        outcome = validate.run(validate.input_model.model_validate(request), context("sql_validate"))
        assert outcome.output.can_execute, outcome.output.messages
        for draft in outcome.artifacts:
            artifacts[draft.key] = Artifact(
                id=draft.key, session_id="s", run_id="r", type=draft.type, title=draft.title,
                payload=draft.payload, resource_refs=draft.resource_refs,
                relations=[ArtifactRelation(relation=ArtifactRelationType.VALIDATED_BY, artifact_id="safety")]
                if draft.key == "sql" else [],
            )
        command = execute.input_model.model_validate({"validation_artifact_id": "sql"})
        assert execute.admit(command, ToolAdmissionContext(
            session_id="s", run_id="r", resource_refs=(ref,), artifact_loader=artifacts.get,
            artifact_relation_loader=lambda *_: (),
        )).status == "allowed"
        rows = execute.run(command, context("sql_execute_readonly")).output.rows
        if request.get("profile", {}).get("top_k"):
            return rows
        row, = rows
        return {key: int(value) for key, value in row.items()}

    return run


LEFT = {"table": "order", "columns": ["a", "customer key"]}
RIGHT = {"table": "items", "columns": ["k", "userid"]}


def test_composite_cardinality(run_profile):
    assert run_profile(profile={"left": LEFT, "right": RIGHT}) == {
        "left_rows": 5, "left_null_rows": 1, "left_distinct_keys": 3, "left_duplicate_rows": 1,
        "left_max_multiplicity": 2, "left_matched_rows": 3, "left_unmatched_rows": 2,
        "right_rows": 6, "right_null_rows": 1, "right_distinct_keys": 3, "right_duplicate_rows": 2,
        "right_max_multiplicity": 3, "right_matched_rows": 4, "right_unmatched_rows": 2,
        "left_matched_distinct_keys": 2, "left_amplified_rows": 2, "left_max_fanout": 3,
        "right_matched_distinct_keys": 2, "right_amplified_rows": 3, "right_max_fanout": 2,
        "inner_rows": 7, "many_to_many_keys": 1,
    }
    assert run_profile(profile={"left": LEFT})["left_distinct_keys"] == 3
    assert set(run_profile(profile={"left": {"table": "empty", "columns": ["id"]}}).values()) == {0}


def test_requires_one_input_with_exact_catalog_names(run_profile):
    with pytest.raises(ValidationError):
        run_profile(sql="SELECT 1", profile={"left": LEFT})
    with pytest.raises(ValidationError):
        run_profile(profile={"left": LEFT, "right": {"table": "items", "columns": ["k"]}})
    with pytest.raises(ToolInputError):
        run_profile(profile={"left": {"table": "items", "columns": ["unknown"]}})


def test_join_keeps_left_collation_and_right_grain(run_profile):
    exact = {"table": "exact", "columns": ["id"]}
    folded = {"table": "folded", "columns": ["id"]}
    forward = run_profile(profile={"left": exact, "right": folded})
    assert forward["inner_rows"] == 3
    assert forward["right_distinct_keys"] == forward["right_matched_rows"] == 2
    assert forward["right_matched_distinct_keys"] == 2
    assert forward["right_amplified_rows"] == 1
    assert forward["right_max_fanout"] == 2
    assert forward["many_to_many_keys"] == 0
    reverse = run_profile(profile={"left": folded, "right": exact})
    assert reverse["inner_rows"] == 6
    assert reverse["many_to_many_keys"] == 1


def test_hot_key_masks_low_coverage(run_profile):
    left = {"table": "skew", "columns": ["id"]}
    row = run_profile(profile={"left": left, "right": {"table": "items", "columns": ["k"]}})
    assert row["left_matched_rows"] == row["left_amplified_rows"] == 98
    assert row["left_matched_distinct_keys"] == 1 and row["left_distinct_keys"] == 3
    assert row["left_max_fanout"] == 3 and row["right_max_fanout"] == 98
    empty = run_profile(profile={"left": left, "right": {"table": "empty", "columns": ["id"]}})
    assert empty["left_max_fanout"] == empty["right_max_fanout"] == empty["inner_rows"] == 0


def test_eight_column_dataset_profile_parity(tmp_path):
    _, snapshot = _snapshot(tmp_path)
    validate = _data_tool(build_product_tool_registry(snapshot), "sql_validate")
    module = importlib.import_module(validate.__class__.__module__.rsplit(".", 1)[0] + ".key_profile")
    names = list("abcdefgh")
    handle = SimpleNamespace(columns=[SimpleNamespace(name=name, type="INTEGER") for name in names])
    profile = module.KeyProfile(left={"table": "s1", "columns": names}, right={"table": "s2", "columns": names})
    sql = module.dataset_profile_sql([handle, handle], profile)
    assert sum(1 for _ in sqlglot.parse_one(sql, dialect="duckdb").walk()) <= 512
    with duckdb.connect() as db:
        for table, values in (("s1", "(1),(1),(2),(NULL)"), ("s2", "(1),(1),(1),(3),(NULL)")):
            fields = ", ".join(f"1 AS {name}" for name in names[:-1])
            db.execute(f"CREATE TABLE {table} AS SELECT {fields}, h FROM (VALUES {values}) t(h)")
        expected = db.execute(module._aggregate(profile, ["s1", "s2"], "duckdb")).fetchone()
        assert db.execute(sql).fetchone() == expected


def test_top_groups_include_null_and_report_pre_limit_totals(run_profile):
    rows = run_profile(profile={"left": LEFT, "top_k": 2})
    assert [(r["k0"], r["k1"], r["freq"]) for r in rows] == [("1", "X", "2"), ("1", "Y", "1")]
    assert all(r["total_rows"] == "5" and r["total_groups"] == "4" for r in rows)
    assert run_profile(profile={"left": LEFT, "top_k": 20})[-1]["k1"] is None
    assert not run_profile(profile={"left": {"table": "empty", "columns": ["id"]}, "top_k": 1})
    for bad in ({"top_k": 21}, {"top_k": 0}, {"top_k": 1, "right": RIGHT}):
        with pytest.raises(ValidationError):
            run_profile(profile={"left": LEFT, **bad})
