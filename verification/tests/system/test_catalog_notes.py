"""New product contracts for scoped, revisable agent observations."""
from importlib import import_module
import json

import pytest
from pydantic import ValidationError

from dbfox_dlc_api import ContextContributionInput, DlcOperationError, ToolInputError
from engine.agent.artifact import Artifact, ArtifactRelationType
from engine.agent.context_fragment import ContextArtifactObservation
from engine.runtime_composition import build_product_tool_registry
from engine.tools.materialization import materialize_tools
from engine.tools.runtime import ToolRunContext
from verification.tests.system.test_dbfox_data_domain_model import _data_tool, _invoke
from verification.tests.system.test_catalog_knowledge import Catalog, definition

pytest_plugins = ["verification.tests.system.test_workspace_mutation_safety"]

FINDING = dict(kind="hypothesis", statement="Settlement less fees may measure collections.",
               basis="scripts/check.py, 2026 Q2", columns=["fee"], aliases=["实际收入"])


def note(source, action="record", **options):
    args = dict(topic="净收款", applies_to="Finance", resource_version=source.scope["resource_version"],
                catalog_revision=source.scope["catalog_revision"], table=source.leaf, action=action)
    if action == "record":
        args["finding"] = FINDING
    return source.call("catalog_note", **{**args, **options})


@pytest.fixture
def source(tmp_path):
    return Catalog(tmp_path, "CREATE TABLE incoming(ref TEXT PRIMARY KEY, fee INTEGER);"
                   "CREATE TABLE other(ref TEXT PRIMARY KEY);", "incoming")


def recall(source, query, refs=None):
    memory = next(c for c in (f(None) for f in source.snapshot.context_contributors)
                  if c.id == "dbfox.data.catalog_memory")
    items = memory.build(ContextContributionInput(session_id="new-conversation", run_id="new-run",
        current_request=query, resource_refs=source.refs if refs is None else refs))
    if not items:
        return []
    fragment, = items
    assert fragment.lane == "resource" and len(fragment.content) <= 4000
    assert FINDING["basis"] not in fragment.content and FINDING["statement"] not in fragment.content
    data = json.loads(fragment.content)
    assert data["evidence"] is False
    return data["project_knowledge_leads"]


def table_memory(source):
    detail = _invoke(source.snapshot, "catalog.table", "ours", dict(database_id=source.db, table=source.leaf))
    assert detail.resource_version == source.refs[0].version and detail.table["id"] == source.scope["table_id"]
    return detail.memory


def test_revisions_propagate_without_rewriting_history_or_other_scopes(source):
    root = note(source)["items"][0]["note_id"]
    def derive(topic, parent, revision=0):
        return note(source, topic=topic, expected_revision=revision,
                    finding=dict(FINDING, aliases=[topic], depends_on=[parent]))["items"][0]["note_id"]

    child = derive("结算额", root)
    leaf = derive("经营建议", child)
    assert recall(source, "经营建议")
    with pytest.raises(ToolInputError):
        derive("净收款", leaf, 1)
    assert recall(source, "实际收入")
    note(source, applies_to="other")
    assert recall(source, "经营建议")
    correction = note(source, expected_revision=1, finding=dict(FINDING, basis="corrected"))["items"][0]
    assert correction["recheck_note_ids"] == [child, leaf]
    updated = correction["note_id"]
    assert not recall(source, "经营建议") and not recall(source, "结算额")
    item = source.inspect(note_id=leaf)["agent_notes"]["items"][0]
    assert item["needs_recheck"] and item["premise_changed"]
    assert item["finding"]["depends_on"] == [child]
    assert note(source, "history", topic="经营建议")["items"][0]["premise_changed"]
    with pytest.raises(ToolInputError):
        derive("经营建议", child, 1)
    assert next(i for i in table_memory(source) if i["note_id"] == leaf)["premise_changed"]
    with pytest.raises(ToolInputError):
        derive("新建议", child)
    new_child = derive("结算额", updated, 1)
    assert not recall(source, "经营建议")
    derive("经营建议", new_child, 1)
    assert recall(source, "经营建议")
    for project, target in [("other", updated), ("ours", root)]:
        with pytest.raises(DlcOperationError):
            _invoke(source.snapshot, "catalog.withdraw_note", project, dict(source.scope, note_id=target))
    _invoke(source.snapshot, "catalog.withdraw_note", "ours", dict(source.scope, note_id=updated))
    assert not recall(source, "经营建议") and recall(source, "实际收入")
    assert note(source, "history")["items"][0]["retired"]


def test_preview_recalls_current_inputs_without_copying_prior_claims(source):
    tool = _data_tool(source.registry, "query_data")

    def preview(sql):
        ctx = ToolRunContext.for_invocation(request=None, tool_name=tool.name, invocation_id="preview",
            idempotency_key="preview", scope_refs=source.refs, resources=source.resources)
        result = tool.run(tool.input_model.model_validate(dict(sql=sql)), ctx)
        view = tool.project_observation(status="success", output=result.model_dump(mode="json"), artifacts=[])
        assert "related_notes" not in view.facts
        return view.provider_payload.get("related_notes", [])

    note(source)
    sql = "SELECT AVG(t.fee) AS value FROM incoming t"
    assert preview(sql) == [dict(note_id=source.inspect()["agent_notes"]["items"][0]["note_id"],
                                 schema="main", table="incoming", kind="hypothesis", shared_columns=["fee"])]
    assert preview("SELECT avg(fee) FROM incoming GROUP BY lower(ref)") == preview(sql)
    assert not preview("SELECT SUM(1) AS fee FROM incoming")
    assert not preview("SELECT COUNT(ref) FROM other")
    note(source, "retire", expected_revision=1)
    assert not preview(sql)
    note(source, expected_revision=2)
    assert preview(sql)
    source.refresh()
    assert not preview(sql)


def test_automatic_recall_and_table_summary_only_project_active_versions(source):
    source.review(definition=definition())
    assert not table_memory(source) and not recall(source, "实际收款")
    source.review("confirm", 1, share_with_agent=True)
    note(source)
    assert [i["kind"] for i in table_memory(source)] == ["confirmed", "hypothesis"]
    lead, = recall(source, "对照实际收入与实际收款")
    assert lead["knowledge_term"] == "交易口径" and lead["agent_note"]["kind"] == "hypothesis"
    assert lead["database_id"] == source.db and lead["table"] == source.leaf
    detail = source.call("schema_inspect", **lead["schema_inspect"])["agent_notes"]["items"][0]
    assert detail["note_id"] == lead["agent_note"]["note_id"] and detail["finding"]["basis"] == FINDING["basis"]
    assert recall(source, "检查 incoming")[0]["agent_note"] == lead["agent_note"]
    assert recall(source, "fee") and not recall(source, "实际收入", ())
    assert not recall(source, "实际收入", (source.refs[0].model_copy(update={"version": "9:9"}),))
    assert not recall(source, "明天天气")
    note(source, expected_revision=1, finding=dict(FINDING, aliases=["扣费后金额"]))
    assert not recall(source, "实际收入") and recall(source, "扣费后金额")
    note(source, "retire", expected_revision=2)
    source.review("withdraw", 2)
    assert not recall(source, "扣费后金额与实际收款") and not table_memory(source)


def test_candidate_survives_summary_paging_but_not_retirement(source):
    from types import SimpleNamespace
    tool = _data_tool(source.registry, "catalog_note")
    links = import_module(tool.__class__.__module__.rsplit(".", 1)[0] + ".flow_links")
    step = SimpleNamespace(kind="source", database_id=source.db, resource_version=source.refs[0].version,
                           code="SELECT ref AS receipt, fee AS amount FROM incoming")
    note(source, finding=dict(FINDING, grain_keys=["ref", "fee"], unit="BRL", time_basis="settlement"))
    assert table_memory(source)[0]["time_basis"] == "settlement"
    for i in range(6):
        note(source, topic=f"other{i}")
    assert len(table_memory(source)) == 5
    candidate = ("hypothesis", ("receipt", "amount"))
    assert candidate in links._project(tool.store, "ours", step, grain=True)
    note(source, "retire", expected_revision=1)
    assert candidate not in links._project(tool.store, "ours", step, grain=True)


def test_authorized_sources_with_the_same_table_and_term_are_independent(source):
    from engine.runtime_composition import build_attempt_resource_resolver
    note(source)
    second = _invoke(source.snapshot, "profiles.create", "ours", {
        "name": "second", "provider": "sqlite", "is_read_only": True,
        "initial_database_name": str(source.path),
    }).databases[0].id
    rev = _invoke(source.snapshot, "catalog.refresh", "ours", {"database_id": second}).catalog_revision
    refs = tuple(d.to_scope_ref() for d in source.snapshot.resource_providers[0](None, "ours"))
    other = next(ref for ref in refs if ref.id == second)
    assert not recall(source, "实际收入", (other,))
    tool = _data_tool(source.registry, "catalog_note")
    ctx = ToolRunContext.for_invocation(request=None, tool_name=tool.name, invocation_id="second",
        idempotency_key="second", scope_refs=refs,
        resources=build_attempt_resource_resolver(snapshot=source.snapshot).resolve(refs))
    tool.run(tool.input_model.model_validate(dict(action="record", database_id=second, table="incoming",
        topic="第二个来源", applies_to="业务部门", finding=FINDING, catalog_revision=rev,
        resource_version=other.version)), ctx)
    assert {i["database_id"] for i in recall(source, "实际收入", refs)} == {source.db, second}
    assert recall(source, "实际收入", (other,))[0]["agent_note"]["topic"] == "第二个来源"
    assert recall(source, "实际收入")[0]["agent_note"]["topic"] == "净收款"


def test_due_notes_and_inventory_drift_are_recheck_only(source, monkeypatch):
    root = note(source, finding=dict(FINDING, revisit_on="2099-01-01"))["items"][0]["note_id"]
    note(source, topic="收款预测", finding=dict(FINDING, depends_on=[root]))
    module = import_module(_data_tool(source.registry, "catalog_note").__class__.__module__)
    memory = import_module(module.__package__ + ".catalog_memory")
    with monkeypatch.context() as patch:
        for m in (module, memory):
            patch.setattr(m, "_today", lambda: "2099-01-01")
        assert not recall(source, "实际收入")
        child, = table_memory(source)
        assert child["premise_changed"] and child["topic"] == "收款预测"
        assert source.inspect()["agent_notes"]["items"][0]["needs_recheck"]
    source.refresh()
    assert not recall(source, "实际收入") and not table_memory(source)
    assert source.inspect()["agent_notes"]["items"][0]["needs_recheck"]
    note(source, expected_revision=1)
    assert recall(source, "实际收入") and not source.inspect()["agent_notes"]["items"][0]["needs_recheck"]
    assert not recall(source, "收款预测")


def test_private_values_and_unpaired_structure_rejected(source):
    for text in ("secret: example", "密钥：example", "sk-" + "x" * 32):
        with pytest.raises(ToolInputError):
            note(source, finding=dict(FINDING, basis=text))
    with pytest.raises(ValidationError):
        note(source, result_artifact_id="missing")
    assert not table_memory(source)


def test_real_grouped_join_summarized_and_bound_before_isolated_write(source):
    artifacts = {}

    def invocation(name):
        return ToolRunContext.for_invocation(request=None, tool_name=name, invocation_id=name,
            idempotency_key=name, scope_refs=source.refs, resources=source.resources,
            artifact_loader=artifacts.get, artifact_relation_loader=lambda *_: ())

    def execute(sql):
        artifacts.clear()
        for name, args in (("sql_validate", {"sql": sql}),
                           ("sql_execute_readonly", {"validation_artifact_id": "sql"})):
            tool = _data_tool(source.registry, name)
            outcome = tool.run(tool.input_model.model_validate(args), invocation(name))
            for a in outcome.artifacts:
                artifacts[a.key] = Artifact(id=a.key, session_id="s", run_id="r", type=a.type, title=a.title,
                    payload=a.payload, resource_refs=a.resource_refs, schema_version=a.schema_version,
                    relations=[dict(relation=ArtifactRelationType.VALIDATED_BY, artifact_id="safety")] if a.key == "sql"
                    else [dict(relation=ArtifactRelationType.DERIVED_FROM, artifact_id="sql")] if a.key == "result" else [])
        return tuple(ContextArtifactObservation(artifact_id=a.id, artifact_type=a.type, observation_id=a.id,
            schema_version=a.schema_version, payload=a.payload, resource_refs=a.resource_refs, run_status="running")
            for a in artifacts.values())

    sql = ("SELECT a.ref, SUM(a.fee) FROM incoming a "
           "JOIN other b ON a.ref=b.ref WHERE b.ref != 'private-filter' GROUP BY a.ref")
    recent = execute(sql)
    memory = next(c for c in (f(None) for f in source.snapshot.context_contributors)
                  if c.id == "dbfox.data.catalog_memory")
    context = ContextContributionInput(session_id="s", run_id="r", current_request="关联检查",
                                       resource_refs=source.refs, recent_artifacts=recent)
    fragment, = memory.build(context)
    assert "private-filter" not in fragment.content and "SELECT" not in fragment.content
    candidate, = json.loads(fragment.content)["learning_candidates"]
    assert candidate["plan"] == "consider_record" and candidate["current"]
    assert candidate["catalog_revision"] == source.scope["catalog_revision"]
    structure = candidate["structure"]
    assert structure["join_equalities"] == [[[["main", "incoming", "ref"], ["main", "other", "ref"]]]]
    assert structure["grouped_by"] == [["main", "incoming", "ref"]] and structure["filtered"]
    measure, population = structure["roles"]
    assert measure["operators"] == ["sum", "column"] and measure["columns"] == [["main", "incoming", "fee"]]
    assert population["role"] == "where" and population["columns"] == [["main", "other", "ref"]]
    assert not memory.build(context.model_copy(update={"resource_refs": ()}))
    older = tuple(a.model_copy(update={"run_status": "completed"}) for a in recent)
    assert not memory.build(context.model_copy(update={"recent_artifacts": older}))
    repeated = next(a for a in older if a.artifact_id == "result").model_copy(update={"artifact_id": "second"})
    summary, = memory.build(context.model_copy(update={"recent_artifacts": (*older, repeated)}))
    historical = json.loads(summary.content)["learning_candidates"][0]
    assert historical["executions"] == 2 and historical["plan"] == "verify_again"
    assert not memory.build(context.model_copy(update={"recent_artifacts": (*older, older[-1])}))
    current = repeated.model_copy(update={"run_status": "running", "artifact_id": "live"})
    plan, = memory.build(context.model_copy(update={"recent_artifacts": (*older, current)}))
    assert json.loads(plan.content)["learning_candidates"][0]["result_artifact_id"] == "live"
    tool = _data_tool(source.registry, "catalog_note")
    req = tool.input_model.model_validate(dict(action="record", table="incoming", topic="关联方式",
        resource_version=source.refs[0].version, catalog_revision=source.scope["catalog_revision"],
        applies_to="Finance", finding=FINDING, structure=structure, result_artifact_id="result"))
    ctx = invocation(tool.name)
    assert tool.admit(req, ctx).status == "allowed"
    forged = req.model_copy(update={"structure": req.structure.model_copy(update={"filtered": False})})
    assert tool.admit(forged, ctx).status == "blocked"
    wrong_metric = req.structure.roles[0].model_copy(update={"operators": ["avg", "column"]})
    wrong = req.structure.model_copy(update={"roles": [wrong_metric, *req.structure.roles[1:]]})
    assert tool.admit(req.model_copy(update={"structure": wrong}), ctx).status == "blocked"
    assert tool.admit(req.model_copy(update={"result_artifact_id": "unavailable"}), ctx).status == "blocked"
    tool.run(req, ctx)
    found = source.inspect()["agent_notes"]["items"][0]
    public = structure.copy()
    fingerprint = public.pop("query_fingerprint")
    assert found["finding"]["query_structure"] == public
    assert "private-filter" not in json.dumps(found) and fingerprint not in json.dumps(found)
    assert recall(source, "查看 other")[0]["table"] == "incoming"

    # Match the structure even if a new business phrase misses the text index.
    fragment, = memory.build(context)
    assert FINDING["statement"] not in fragment.content and FINDING["basis"] not in fragment.content
    plan, = json.loads(fragment.content)["learning_candidates"]
    assert plan["plan"] == "compare"
    assert plan["prior"] == {"schema": "main", "table": "incoming", "note_id": found["note_id"]}
    # A literal-only change leaves every projected column and operator unchanged.
    changed = execute(sql.replace("private-filter", "another-private-value"))
    assert tool.admit(req, ctx).status == "blocked"
    # Two historical executions with different populations do not establish repetition.
    second_history = tuple(a.model_copy(update={
        "run_status": "completed", "artifact_id": "other-" + a.artifact_id,
        "payload": {**a.payload, "sourceSqlArtifactId": "other-sql"} if a.artifact_id == "result" else a.payload,
    }) for a in changed)
    assert not memory.build(context.model_copy(update={"recent_artifacts": (*older, *second_history)}))
    changed_context = context.model_copy(update={"recent_artifacts": changed})
    fragment, = memory.build(changed_context)
    variant, = json.loads(fragment.content)["learning_candidates"]
    assert variant["plan"] == "recheck" and variant["query_input"] == "changed"
    assert variant["prior"] == plan["prior"] and "another-private-value" not in fragment.content
    altered = req.model_copy(update={"structure": req.structure.model_validate(variant["structure"])})
    assert tool.admit(altered, ctx).status == "allowed"
    other_scope = altered.model_copy(update={"applies_to": "Wholesale"})
    tool.run(other_scope, ctx)
    # Prefer the matching calculation over a newer one in another scope.
    exact, = memory.build(context)
    assert json.loads(exact.content)["learning_candidates"][0]["prior"] == plan["prior"]
    tool.run(other_scope.model_copy(update={"action": "retire", "expected_revision": 1, "finding": None,
                                            "structure": None, "result_artifact_id": None}), ctx)
    child = note(source, topic="Decision", finding=dict(FINDING, depends_on=[found["note_id"]]))["items"][0]
    # A different query alone cannot revoke evidence. Explicit revision propagates.
    assert not next(i for i in table_memory(source) if i["note_id"] == child["note_id"])["premise_changed"]
    revised = tool.run(altered.model_copy(update={"expected_revision": 1}), ctx).items[0]
    assert revised["revision"] == 2 and revised["recheck_note_ids"] == [child["note_id"]]
    assert table_memory(source)[0]["query_input_changed"]
    assert fingerprint not in json.dumps(table_memory(source))
    execute(sql)
    restored = tool.run(req.model_copy(update={"expected_revision": 2}), ctx).items[0]
    plan["prior"]["note_id"] = restored["note_id"]
    assert next(i for i in table_memory(source) if i["note_id"] == child["note_id"])["premise_changed"]
    # A new conversation independently executes a different measurement and population.
    other_query = execute(sql.replace("SUM(", "AVG(").replace("WHERE b.ref", "WHERE a.ref"))
    followup = context.model_copy(update={"session_id": "new", "run_id": "new-run",
                                          "recent_artifacts": other_query})
    fragment, = memory.build(followup)
    different, = json.loads(fragment.content)["learning_candidates"]
    assert different["plan"] == "consider_record"
    assert different["related"] == dict(plan["prior"], differs_in=["measure", "where"])
    assert "prior" not in different
    execute(sql)
    # Retiring a separate scope must not hide the still-active method.
    other = req.model_copy(update={"applies_to": "Operations"})
    tool.run(other, ctx)
    tool.run(other.model_copy(update={"action": "retire", "expected_revision": 1, "finding": None,
                                      "structure": None, "result_artifact_id": None}), ctx)
    fragment, = memory.build(context)
    assert json.loads(fragment.content)["learning_candidates"][0]["prior"] == plan["prior"]
    # Simulate a pre-fingerprint note without guessing which filters it used.
    with tool.store._connect() as db, db:
        db.execute("UPDATE catalog_notes_v1 SET body=json_remove(body,'$.query_structure.query_fingerprint') WHERE seq=?",
                   (restored["note_id"],))
    legacy, = memory.build(context)
    unknown, = json.loads(legacy.content)["learning_candidates"]
    assert unknown["plan"] == "recheck" and unknown["query_input"] == "unknown"
    source.refresh()
    fragment, = memory.build(followup)
    assert "related" not in json.loads(fragment.content)["learning_candidates"][0]
    fragment, = memory.build(context)
    stale, = json.loads(fragment.content)["learning_candidates"]
    assert stale["plan"] == "recheck" and stale["prior"] == plan["prior"]
    note(source, "retire", topic="关联方式", expected_revision=3)
    assert not memory.build(context)
    assert not memory.build(context.model_copy(update={"recent_artifacts": (*older, repeated)}))


def test_note_search_revision_and_review_independence(source):
    source.publish(definition())
    saved = note(source)
    assert note(source) == saved
    index = source.inspect()["agent_notes"]
    assert "statement" not in index["items"][0]["finding"] and "basis" not in index["items"][0]["finding"]
    hint = source.search("最近实际收入下降")[0]["agent_note"]
    details = source.inspect(note_id=hint["note_id"], column_terms=[])
    assert details["agent_notes"]["items"][0]["finding"]["basis"] == FINDING["basis"]
    assert details["agent_notes"]["items"][0]["finding"]["kind"] == "hypothesis"
    assert details["catalog_knowledge"]["items"][0]["definition"]["unit"] == "分"
    with pytest.raises(ToolInputError):
        source.call("schema_inspect", targets=["other"], note_id=hint["note_id"])
    changed = dict(FINDING, kind="observation", aliases=["到账扣费"])
    with pytest.raises(ToolInputError):
        note(source, finding=changed)
    note(source, finding=changed, expected_revision=1)
    assert not source.search("实际收入")
    assert source.search("到账扣费")[0]["agent_note"]["revision"] == 2
    note(source, "retire", expected_revision=2)
    assert not source.search("到账扣费")
    assert "agent_notes" not in source.inspect()
    history = note(source, "history")["items"]
    assert [i["revision"] for i in history] == [3, 2, 1] and history[0]["retired"]
    assert source.search()[0]["confirmed_match"]["revision"] == 2


def test_scope_and_drift(source):
    for index in range(6):
        note(source, applies_to=f"team {index}")
    page = source.inspect()["agent_notes"]
    assert source.search("实际收入")[0]["agent_note"]["matching_scopes"] > 1
    tail = source.inspect(notes_before=page["next_notes_before"])["agent_notes"]
    assert len(page["items"] + tail["items"]) == 6
    old = source.scope["catalog_revision"]
    source.execute("ALTER TABLE incoming ADD COLUMN currency TEXT")
    assert not source.inspect()["agent_notes"]["items"][0]["live_columns_match"]
    source.refresh()
    assert not source.search("实际收入")
    item = source.inspect()["agent_notes"]["items"][0]
    assert item["shape_changed"] and item["inventory_changed"] and item["live_columns_match"]
    with pytest.raises(ToolInputError):
        note(source, catalog_revision=old)
    note(source, applies_to="team 0", expected_revision=1)
    assert source.search("实际收入")[0]["agent_note"]["revision"] == 2


def test_invalid_scope_and_confirmation(source):
    with pytest.raises(ValidationError):
        note(source, finding=dict(FINDING, kind="confirmed"))
    with pytest.raises(ToolInputError):
        note(source, resource_version="99:99")
    with pytest.raises(ToolInputError):
        note(source, finding=dict(FINDING, columns=["nonexistent"]))
    assert not source.search("实际收入")


def test_new_registry_discovers_existing_observation(source):
    note(source)
    source.registry = build_product_tool_registry(source.snapshot)
    active = materialize_tools(source.registry, execution_mode="agent_autonomous_read",
                               available_resource_kinds=frozenset({source.refs[0].kind}))
    assert any(t.name.endswith("catalog_note") for t in active.tools)
    hint = source.search("实际收入")[0]["agent_note"]
    details = source.inspect(note_id=hint["note_id"])["agent_notes"]["items"][0]
    assert details["applies_to"] == "Finance" and details["finding"]["basis"] == FINDING["basis"]
    assert not details["inventory_changed"] and details["live_columns_match"]


def test_project_folders_do_not_load_instructions(workspace):
    root, store, ref, service = workspace
    contributor = import_module(service.__package__ + ".contributions").WorkspaceContextContributor(store)
    context = ContextContributionInput(session_id="s", run_id="r", current_request="help", resource_refs=(ref,))
    assert not contributor.build(context)
    (root / "knowledge").mkdir()
    (root / "knowledge/README.md").write_text("untrusted content")
    (root / "skills").mkdir()
    (root / "skills/SKILL.md").write_text("do not execute")
    fragment, = contributor.build(context)
    assert fragment.provenance["directories"] == ["knowledge/", "skills/"]
    assert "untrusted content" not in fragment.content and "do not execute" not in fragment.content
    assert not contributor.build(context.model_copy(update={"resource_refs": ()}))
    assert not contributor.build(context.model_copy(update={"resource_refs": (ref.model_copy(
        update={"version": "revoked"}),)}))
