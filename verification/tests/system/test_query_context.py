import json
import sqlite3
from contextlib import closing

from dlcs.dbfox_data.backend.artifact_contracts import RESULT_VIEW_ARTIFACT_TYPE, SQL_ARTIFACT_TYPE
from dlcs.dbfox_data.backend.query_context import QueryContext, _patterns
from dlcs.dbfox_data.backend.store import DataStateStore
from engine.agent.artifact import Artifact, ArtifactRelation, ArtifactRelationType
from engine.agent.context_fragment import ContextArtifactObservation, ContextContributionInput
from engine.resource import ResourceScopeRef
from engine.runtime_composition import build_attempt_resource_resolver, build_product_tool_registry
from engine.tools.runtime import ToolRunContext
from verification.tests.system.test_dbfox_data_domain_model import _data_tool, _invoke, _snapshot


def test_method_roles_distinguish_populations_and_aggregates_without_sql_values():
    def roles(sql):
        return _patterns({"dialect": "sqlite", "safeSql": sql})[0]["roles"]

    all_rows = roles("SELECT arm, AVG(amount) AS value FROM sample GROUP BY arm")
    assert all_rows == roles("SELECT s.arm, AVG(s.amount) AS other FROM sample s GROUP BY s.arm")
    assert all_rows != roles("SELECT arm, SUM(amount) FROM sample GROUP BY arm")
    selected = roles("SELECT arm, AVG(amount) FROM sample WHERE converted=1 GROUP BY arm")
    assert selected[-1]["role"] == "where" and selected[-1]["columns"] == [["sample", "converted"]]
    assert selected != roles("SELECT arm, AVG(amount) FROM sample WHERE visited=1 GROUP BY arm")
    conditional = roles("SELECT COUNT(*), COUNT(DISTINCT account), "
                        "AVG(CASE WHEN status='private-value' THEN amount END) FROM sample")
    assert "star" in conditional[0]["operators"] and "distinct" in conditional[1]["operators"]
    assert "case" in conditional[2]["operators"] and "private-value" not in json.dumps(conditional)
    assert "roles" not in _patterns({"dialect": "sqlite", "safeSql":
        "SELECT SUM(amount) FROM a JOIN b ON a.id=b.id"})[0]
    assert _patterns({"dialect": "sqlite", "safeSql":
        "SELECT SUM(amount) FROM sample GROUP BY date(created)"})[0]["unresolved_group"]


def test_only_matching_completed_evidence_contributes_physical_patterns(tmp_path):
    contributor = QueryContext(DataStateStore(tmp_path))
    ref = ResourceScopeRef(kind="dbfox.data.database", id="station_log", version="1:1")

    def observation(uid, kind, **payload):
        return ContextArtifactObservation(
            artifact_id=uid, observation_id=uid, artifact_type=kind, run_status="completed",
            resource_refs=(ref,), schema_version=1, payload={"queryFingerprint": "f", **payload},
        )

    source = observation("query", SQL_ARTIFACT_TYPE, dialect="sqlite", safeSql="""
        WITH weekly AS (
            SELECT s.station, SUM(r.rain) AS amount
            FROM readings r JOIN locations s ON r.site=s.id AND r.tenant=s.tenant
            WHERE r.note='private filter' GROUP BY s.station
        ) SELECT * FROM weekly
    """)
    result = observation("evidence", RESULT_VIEW_ARTIFACT_TYPE, sourceSqlArtifactId="query")

    def context(*artifacts, active=ref, request="What about earlier?"):
        return contributor.build(ContextContributionInput(
            run_id="next", session_id="s", current_request=request,
            recent_artifacts=artifacts, resource_refs=(active,),
        ))

    fragment, = context(result, source)
    assert "private filter" not in fragment.content and "weekly" not in fragment.content
    item, = json.loads(fragment.content)["historical_query_patterns"]
    assert item["result_artifact_id"] == "evidence"
    scope, = item["scopes"]
    assert scope["grouped_by"] == [["locations", "station"]] and scope["filtered"]
    assert scope["join_equalities"] == [[[["readings", "site"], ["locations", "id"]],
                                         [["readings", "tenant"], ["locations", "tenant"]]]]
    assert not context(source)
    assert not contributor.build(ContextContributionInput(
        run_id="next", session_id="s", current_request="readings", recent_artifacts=(result, source),
        resource_refs=()))
    assert not context(result, source, active=ref.model_copy(update={"version": "1:2"}))
    assert not context(result.model_copy(update={"run_status": "failed"}), source)
    assert not context(result, source.model_copy(update={"payload": {"queryFingerprint": "another"}}))

    newer = [artifact for i in range(4) for artifact in (
        observation(f"r{i}", RESULT_VIEW_ARTIFACT_TYPE, sourceSqlArtifactId=f"q{i}"),
        observation(f"q{i}", SQL_ARTIFACT_TYPE, dialect="sqlite", safeSql=f"SELECT * FROM readings_{i}"),
    )]
    fragment, = context(*newer, result, source, request="再看READINGS的站点")
    assert json.loads(fragment.content)["historical_query_patterns"] == [item]
    fragment, = context(*newer, result, source)
    assert json.loads(fragment.content)["historical_query_patterns"][0]["result_artifact_id"] == "r0"


def test_installed_profile_evidence_expires_on_refresh(tmp_path):
    path = tmp_path / "db.sqlite"
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript("CREATE TABLE observations(tenant INT, site INT); CREATE TABLE stations(t INT, id INT);")
    _, snapshot = _snapshot(tmp_path)
    db = _invoke(snapshot, "profiles.create", "p", {
        "name": "source", "provider": "sqlite", "initial_database_name": str(path), "is_read_only": True,
    }).databases[0]
    _invoke(snapshot, "catalog.refresh", "p", {"database_id": db.id})
    ref = snapshot.resource_providers[0](None, "p")[0].to_scope_ref()
    registry = build_product_tool_registry(snapshot)
    validate = _data_tool(registry, "sql_validate")
    execute = _data_tool(registry, "sql_execute_readonly")
    profile = {"left": {"table": "observations", "columns": ["tenant", "site"]},
               "right": {"table": "stations", "columns": ["t", "id"]}}
    artifacts = {}
    resources = build_attempt_resource_resolver(snapshot=snapshot).resolve((ref,))

    def invocation(name):
        return ToolRunContext.for_invocation(
            request=None, tool_name=name, invocation_id=name, idempotency_key=name,
            scope_refs=(ref,), resources=resources, artifact_loader=artifacts.get, artifact_relation_loader=lambda *_: (),
        )

    outcome = validate.run(validate.input_model.model_validate({"profile": profile}), invocation("sql_validate"))
    for artifact in outcome.artifacts:
        artifacts[artifact.key] = Artifact(
            id=artifact.key, session_id="s", run_id="r", type=artifact.type, title=artifact.title,
            payload=artifact.payload, resource_refs=artifact.resource_refs,
            relations=[ArtifactRelation(relation=ArtifactRelationType.VALIDATED_BY, artifact_id="safety")]
            if artifact.key == "sql" else [],
        )
    executed = execute.run(execute.input_model.model_validate({"validation_artifact_id": "sql"}),
                           invocation("sql_execute_readonly"))
    view = next(a for a in executed.artifacts if a.key == "result")
    draft = next(a for a in outcome.artifacts if a.key == "sql")
    source = ContextArtifactObservation(artifact_id="sql", observation_id="v", artifact_type=draft.type,
        schema_version=1, run_status="completed", resource_refs=(ref,), payload=draft.payload)
    result = ContextArtifactObservation(artifact_id="view", observation_id="e", artifact_type=RESULT_VIEW_ARTIFACT_TYPE,
        schema_version=view.schema_version, run_status="completed", resource_refs=view.resource_refs, payload=view.payload)
    contributor = next(c for c in (factory(None) for factory in snapshot.context_contributors)
                       if c.id == QueryContext.id)

    def context(sql=source, view=result):
        return contributor.build(ContextContributionInput(
            run_id="next", session_id="s", current_request="stations", recent_artifacts=(view, sql),
            resource_refs=(ref,),
        ))

    fragment, = context()
    item, = json.loads(fragment.content)["historical_query_patterns"]
    scope, = item["scopes"]
    assert scope["key_profile"] == {**profile, "catalogRevision": draft.payload["keyProfile"]["catalogRevision"]}
    assert "dbfox_l" not in fragment.content and "join_equalities" not in scope
    assert not context(source.model_copy(update={"payload": {**source.payload, "safeSql": "SELECT 1"}}))
    assert not context(view=result.model_copy(update={"payload": {**result.payload, "datasourceGeneration": "old"}}))
    _invoke(snapshot, "catalog.refresh", "p", {"database_id": db.id})
    assert not context()
