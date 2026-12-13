"""Ecommerce contracts plus real signed Data/Workbook/Action Run composition."""
from __future__ import annotations

import hashlib
import json

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from dbfox_dlc_api import (
    Artifact, ArtifactRepresentationResult, DataFrameField, DataFramePage,
    ResourceScopeRef, ToolInputError, ToolKey,
)
from engine.agent.repositories.artifact import ArtifactRepository
from engine.agent.repositories.session import SessionRepository
from engine.agent.references import ConversationInputReference
from engine.api.agent_results import api_project_artifact
from engine.attachments import ATTACHMENT_RESOURCE_KIND, AttachmentService
from engine.dlc import BuiltinContributionSet, ContributionCompiler, DlcPackageService
from engine.models import AgentRun, AgentToolInvocation, Project
from engine.runtime_composition import (
    active_runtime_snapshot, authorize_conversation_resources, build_product_run_loop,
    build_product_tool_registry, initialize_runtime_snapshot, set_active_runtime_snapshot,
)
from engine.tools.runtime import ToolRunContext
from scripts.build_dbfox_data_dlc_fixture import build_dbfox_data_dlc_fixture
from verification.support.metadata import create_migrated_metadata_engine
from verification.testkit.ecommerce_fixture import build_ecommerce_package, seed_business_inputs
from verification.testkit.scripted_provider import answer_events, tool_call_events


def install_ecommerce(service, directory):
    archive, built = build_ecommerce_package(directory)
    service.trust_publisher_from_file(archive, expected_package_digest=built.package_digest,
                                    expected_publisher_key_id=built.publisher_fingerprint)
    service.install_from_file(archive)
    service.set_desired_enabled("dbfox.ecommerce", True)


@pytest.fixture(scope="module")
def comparison_tool(tmp_path_factory):
    root = tmp_path_factory.mktemp("ecommerce-contracts")
    service = DlcPackageService(root / "dlcs")
    install_ecommerce(service, root)
    snapshot = ContributionCompiler(service.storage_root).compile(built_ins=BuiltinContributionSet())
    assert snapshot.activation_failures == ()
    return snapshot.tools[0].tool


def page(records, **flags):
    keys = list(records[0]) if records else ["dimension", "amount", "currency", "period_start", "period_end_exclusive"]
    return DataFramePage(fields=[DataFrameField(key=f"column_{index}", name=key, values=[row[key] for row in records]) for index, key in enumerate(keys)],
                         page=1, page_size=500, row_count=len(records), has_next_page=False, latency_ms=0, **flags)


def row(key, amount, **changes):
    return {"dimension": key, "amount": amount, "currency": "CNY", "period_start": "2026-10-01",
            "period_end_exclusive": "2026-11-01", **changes}


def invoke_tool(tool, actual_frame, target_frame, **changes):
    artifacts = {f"artifact_{name}": Artifact(id=f"artifact_{name}", session_id="session-test", run_id="run-test",
        turn_id="turn-test", type="acme.result", title=name,
        resource_refs=(ResourceScopeRef(kind="acme.database", id=name, version="1"),)) for name in ("actual", "target")}

    def read(identity, _kind, request):
        assert request.parameters == {"page": 1, "page_size": 500, "count_mode": "exact"}
        return ArtifactRepresentationResult(representation_type="dbfox.dataframe.v1", representation_version=1,
            operation="page", payload=(actual_frame if identity == "artifact_actual" else target_frame).model_dump(mode="json"),
            consistency="live_reexecution", read_at="2026-11-22T00:00:00Z", read_id=f"read_{identity}",
            source_version="1", source_fingerprint="fingerprint")

    actual_mapping = {field.name: field.key for field in actual_frame.fields}
    target_mapping = {field.name: field.key for field in target_frame.fields}
    actual_selection = {"artifact_id": "artifact_actual", **actual_mapping, **changes.pop("actual", {})}
    target_selection = {"artifact_id": "artifact_target", **target_mapping, **changes.pop("target", {})}
    request = tool.input_model.model_validate({"actual": actual_selection,
        "target": target_selection, "period_start": "2026-10-01", "period_end_exclusive": "2026-11-01",
        "currency": "CNY", **changes})
    return tool.run(request, ToolRunContext(idempotency_key="contract", artifact_loader=artifacts.get,
                                          artifact_representation_reader=read))


def test_exact_money_and_reconciled_gap(comparison_tool):
    result = invoke_tool(comparison_tool, page([row("0001", "0.10"), row("0002", "0.20")]),
                         page([row("0001", "0.20"), row("0002", "0.30")]))
    report = result.output.report
    assert report.status == "ready"
    assert report.totals.comparable_actual == "0.30"
    assert report.totals.comparable_gap == "-0.20"
    assert report.totals.attainment_percent == "60.00"
    assert len(report.sources[0].content_sha256) == 64
    assert len(result.artifacts[0].relations) == 2


@pytest.mark.parametrize("change,code", [
    ({"amount": None}, "INVALID_AMOUNT"), ({"amount": 0.1}, "INVALID_AMOUNT"),
    ({"amount": "NaN"}, "INVALID_AMOUNT"), ({"amount": "0.001"}, "INVALID_AMOUNT"),
    ({"currency": "USD"}, "CURRENCY_MISMATCH"), ({"period_start": "2026-09-01"}, "PERIOD_MISMATCH"),
    ({"dimension": " 0001"}, "UNCLEAN_DIMENSION"),
])
def test_bad_business_inputs_block_amount_claims(comparison_tool, change, code):
    entry = {**row("0001", "0.10"), **change}
    report = invoke_tool(comparison_tool, page([entry]), page([row("0001", "1.00")])).output.report
    assert report.status == "blocked" and report.totals is None and report.findings == []
    assert report.issues[0].code == code


def test_duplicate_dimensions_never_silently_double_count(comparison_tool):
    report = invoke_tool(comparison_tool, page([row("A", "1"), row("A", "2")]), page([row("A", "4")])).output.report
    assert report.status == "blocked"
    assert any(issue.code == "DUPLICATE_DIMENSION" for issue in report.issues)


def test_missing_values_are_unknown_and_zero_targets_have_no_rate(comparison_tool):
    report = invoke_tool(comparison_tool, page([row("A", "3"), row("B", "2")]),
                         page([row("A", "0"), row("C", "1")])).output.report
    assert report.status == "partial"
    assert report.totals.attainment_percent is None
    assert report.totals.comparable_groups == 1 and report.totals.total_groups == 3
    assert next(item for item in report.findings if item.dimension == "C").actual is None
    assert next(item for item in report.findings if item.dimension == "B").target is None


def test_truncated_source_is_rejected_before_calculation(comparison_tool):
    with pytest.raises(ToolInputError, match="截断"):
        invoke_tool(comparison_tool, page([row("A", "1")], source_truncated=True), page([row("A", "2")]))


def test_minor_units_are_explicit_not_guessed(comparison_tool):
    report = invoke_tool(comparison_tool, page([row("A", "15")]), page([row("A", "0.30")]),
                         actual={"artifact_id": "artifact_actual", "amount_unit": "minor"}).output.report
    assert report.totals.comparable_actual == "0.15" and report.totals.attainment_percent == "50.00"


def test_declared_scope_is_explicit_and_never_reported_as_row_verified(comparison_tool):
    frame = page([{"dimension": "A", "amount": "12.30"}])
    with pytest.raises(ValueError, match="scope requires"):
        invoke_tool(comparison_tool, frame, frame)
    result = invoke_tool(comparison_tool, frame, frame,
        actual={"scope_basis": "declared"}, target={"scope_basis": "declared"})
    report = result.output.report
    assert report.status == "ready"
    assert report.totals.comparable_actual == "12.30"
    assert [(issue.code, issue.severity, issue.source) for issue in report.issues] == [
        ("DECLARED_SCOPE", "warning", "actual"), ("DECLARED_SCOPE", "warning", "target")]
    assert report.request.actual.scope_basis == "declared"


def test_declared_scope_does_not_erase_invalid_amounts(comparison_tool):
    result = invoke_tool(comparison_tool, page([{"dimension": "A", "amount": None}]),
        page([{"dimension": "A", "amount": "100.00"}]),
        actual={"scope_basis": "declared"}, target={"scope_basis": "declared"})
    assert result.output.report.status == "blocked"
    assert result.output.report.totals is None
    assert result.output.report.issues[0].code == "INVALID_AMOUNT"


def test_declared_scope_cannot_silently_discard_selected_columns(comparison_tool):
    with pytest.raises(ValueError, match="cannot silently ignore"):
        invoke_tool(comparison_tool, page([row("A", "1.00")]), page([row("A", "1.00")]),
            actual={"scope_basis": "declared"})


class BusinessSourcesProvider:
    """Only scripts decisions. Files, queries, workers and settlements are real."""
    def __init__(self, registry, database_id, attachment_id):
        self.registry, self.database_id, self.attachment_id = registry, database_id, attachment_id
        self.step, self.workbook_id, self.validation_id = 0, None, None
        self.results = []
        self.seen = set()

    def stream(self, *, messages, **kwargs):
        for item in messages:
            if item.get("type") != "function_call_output" or item["call_id"] in self.seen:
                continue
            self.seen.add(item["call_id"])
            output = json.loads(item["output"])
            assert output["status"] == "succeeded", output
            facts = output["facts"]
            if "database_id" in facts:
                self.workbook_id = facts["database_id"]
            if "validation_artifact_id" in facts:
                self.validation_id = facts["validation_artifact_id"]
            if "artifact_id" in facts and "rows" in facts:
                self.results.append(facts["artifact_id"])
        sql = ("SELECT sku AS dimension, CAST(SUM(net_cents) AS TEXT) AS amount, 'CNY' AS currency, "
               "'2026-10-01' AS period_start, '2026-11-01' AS period_end_exclusive FROM orders "
               "WHERE status='paid' AND paid_at>='2026-10-01' AND paid_at<'2026-11-01' GROUP BY sku ORDER BY sku")
        steps = [
            ("workbook_inspect", {"attachment_id": self.attachment_id}),
            ("workbook_prepare", {"attachment_id": self.attachment_id, "sheet": "销售目标", "header_row": 1,
                                  "column_types": {"dimension": "text", "amount": "decimal", "period_start": "text", "period_end_exclusive": "text", "currency": "text"}}),
            ("sql_validate", {"database_id": self.database_id, "sql": sql}),
            ("sql_execute_readonly", {"database_id": self.database_id, "validation_artifact_id": self.validation_id}),
            ("sql_validate", {"database_id": self.workbook_id, "sql": 'SELECT dimension, amount, currency, period_start, period_end_exclusive FROM data ORDER BY dimension'}),
            ("sql_execute_readonly", {"database_id": self.workbook_id, "validation_artifact_id": self.validation_id}),
        ]
        if self.step < len(steps):
            name, arguments = steps[self.step]
            self.step += 1
            yield from tool_call_events(call_id=f"source-{self.step}", tool_name=self.registry.provider_name_for_key(
                ToolKey(owner_id="dbfox.data", local_name=name)), arguments=arguments)
        else:
            yield from answer_events("实际金额以分计，目标金额以元计，供后续确定性对比。" +
                                     "".join("{{cite:" + identity + "}}" for identity in self.results))


def test_database_excel_to_verified_comparison_through_production_paths(tmp_path, monkeypatch):
    root = tmp_path / "runtime"
    monkeypatch.setenv("DBFOX_RUNTIME_DIR", str(root))
    metadata = root / "metadata.sqlite3"
    monkeypatch.setenv("DBFOX_DATABASE_URL", f"sqlite:///{metadata}")
    metadata_engine = create_migrated_metadata_engine(metadata)
    factory = sessionmaker(bind=metadata_engine, expire_on_commit=False)
    monkeypatch.setattr("engine.runtime_composition.SessionLocal", factory)
    database, workbook = seed_business_inputs(tmp_path)
    service = DlcPackageService(root / "dlcs")
    built = build_dbfox_data_dlc_fixture(tmp_path / "archives")
    service.trust_publisher_from_file(built.archive, expected_package_digest=built.package_digest,
                                    expected_publisher_key_id=built.publisher_fingerprint)
    service.install_from_file(built.archive)
    service.set_desired_enabled("dbfox.data", True)
    install_ecommerce(service, tmp_path / "archives")
    previous = active_runtime_snapshot()
    try:
        snapshot = initialize_runtime_snapshot(storage_root=service.storage_root)
        assert not snapshot.activation_failures
        with factory() as db:
            db.add(Project(id="commerce-project", name="合成经营数据")); db.flush()
            conversation = SessionRepository(db).create(project_id="commerce-project", title="经营目标对比")
            conversation_id = conversation.id
            db.commit()
        profile = snapshot.get_operation("dbfox.data", "profiles.create")
        from dbfox_dlc_api import DlcOperationContext, RequestedResourceRef
        created = profile.spec.handler(profile.spec.input_model.model_validate({"name": "合成订单", "provider": "sqlite",
            "initial_database_name": str(database)}), DlcOperationContext(dlc_id="dbfox.data", operation_name="profiles.create", project_id="commerce-project"))
        database_id = created.databases[0].id
        with factory() as db:
            content = workbook.read_bytes()
            temporary = root / "upload.tmp"; temporary.write_bytes(content)
            attachment = AttachmentService(db).publish(conversation_id, temporary=temporary, name=workbook.name,
                media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", size=len(content),
                digest=hashlib.sha256(content).hexdigest(), key="sales-target-upload")
            reference = ConversationInputReference(label=attachment.display_name,
                object={"kind": ATTACHMENT_RESOURCE_KIND, "id": attachment.id, "version": attachment.content_sha256})
            refs = authorize_conversation_resources(db, conversation_id, [
                RequestedResourceRef(kind=ATTACHMENT_RESOURCE_KIND, id=attachment.id),
                RequestedResourceRef(kind="dbfox.data.database", id=database_id)])
            sessions = SessionRepository(db)
            admitted = sessions.admit(session_id=conversation_id, resource_refs=refs, references=(reference,),
                content="准备订单实际金额和 Excel 销售目标两个完整来源供对比，实际金额以分计。", idempotency_key="business-sources",
                llm_credential_id="scripted", model_name="gpt-5.4", api_base=None, request_payload={})
            AttachmentService(db).admit(conversation_id, admitted.input_id, (reference,))
            lease = sessions.claim(session_id=conversation_id, owner="business-sources", ttl_seconds=240)
            sessions.promote_next_input(lease=lease)
            db.commit()
            attachment_id = attachment.id
        registry = build_product_tool_registry(snapshot)
        provider = BusinessSourcesProvider(registry, database_id, attachment_id)
        loop = build_product_run_loop(session_factory=factory, snapshot=snapshot)
        loop.model_factory = lambda _settings: provider
        try:
            loop.execute(lease=lease, run_id=admitted.run_id)
        finally:
            loop.close()
        with factory() as db:
            run = db.get(AgentRun, admitted.run_id)
            assert run.status == "completed", run.result_json
            artifacts = ArtifactRepository(db).list_for_run(run.id)
            sources = [next(a for a in artifacts if a.id == identity) for identity in provider.results]
            invocations = db.scalars(select(AgentToolInvocation).where(AgentToolInvocation.run_id == run.id)).all()
            assert len(invocations) == 6 and all(item.status == "succeeded" for item in invocations)
            SessionRepository(db).release(lease=lease)
            db.commit()
        assert len(sources) == 2
        from engine.api.agent_results import api_artifact_representation_read
        from dbfox_dlc_api import ArtifactRepresentationRequest
        selections = []
        with factory() as db:
            for source in sources:
                represented = api_artifact_representation_read(source.id, "dbfox.dataframe.v1",
                    ArtifactRepresentationRequest(operation="page", parameters={"page_size": 1}), db, session_id=conversation_id)
                frame = DataFramePage.model_validate(represented.payload)
                selections.append({"artifact_id": source.id, **{field.name: field.key for field in frame.fields}})
        # The Agent composes capabilities through its one production RunLoop.
        # No ecommerce Operation, configuration page, fixed recipe or cross-DLC RPC.
        assert not any(item.dlc_id == "dbfox.ecommerce" for item in snapshot.operations)
        request = {"actual": {**selections[0], "amount_unit": "minor"}, "target": selections[1],
            "period_start": "2026-10-01", "period_end_exclusive": "2026-11-01", "currency": "CNY"}
        with factory() as db:
            resources = authorize_conversation_resources(db, conversation_id, [
                RequestedResourceRef(kind=ref.kind, id=ref.id) for ref in {ref.canonical(): ref for a in sources for ref in a.resource_refs}.values()])
            sessions = SessionRepository(db)
            comparison = sessions.admit(session_id=conversation_id, resource_refs=resources,
                references=tuple(ConversationInputReference(label=a.title, artifact_id=a.id) for a in sources),
                content="比较上述实际金额与销售目标，并提供来源。", idempotency_key="agent-comparison",
                llm_credential_id="scripted", model_name="gpt-5.4", api_base=None, request_payload={})
            comparison_lease = sessions.claim(session_id=conversation_id, owner="agent-comparison", ttl_seconds=240)
            sessions.promote_next_input(lease=comparison_lease); db.commit()

        class ComparisonProvider:
            sent = False
            def stream(self, *, messages, **kwargs):
                if not self.sent:
                    self.sent = True
                    yield from tool_call_events(call_id="domain-comparison", tool_name=registry.provider_name_for_key(
                        ToolKey(owner_id="dbfox.ecommerce", local_name="ecommerce_compare_targets")), arguments=request)
                else:
                    with factory() as db:
                        report = next(a for a in ArtifactRepository(db).list_for_run(comparison.run_id)
                            if a.type == "dbfox.ecommerce.target_comparison")
                    yield from answer_events("目标差额为 -119.60，达成率 40.20%。{{cite:" + report.id + "}}")

        loop = build_product_run_loop(session_factory=factory, snapshot=snapshot)
        comparison_provider = ComparisonProvider()
        loop.model_factory = lambda _settings: comparison_provider
        try: loop.execute(lease=comparison_lease, run_id=comparison.run_id)
        finally: loop.close()
        with factory() as db:
            completed = db.get(AgentRun, comparison.run_id)
            assert completed.status == "completed", completed.result_json
            report = next(a for a in ArtifactRepository(db).list_for_run(comparison.run_id)
                if a.type == "dbfox.ecommerce.target_comparison")
            assert report.payload["totals"]["comparable_actual"] == "80.40"
            assert report.payload["totals"]["comparable_target"] == "200.00"
            assert report.payload["totals"]["comparable_gap"] == "-119.60"
            assert report.payload["totals"]["attainment_percent"] == "40.20"
            assert {r.artifact_id for r in report.relations} == {a.id for a in sources}
            assert len(db.scalars(select(AgentToolInvocation).where(AgentToolInvocation.run_id == comparison.run_id)).all()) == 1
            SessionRepository(db).release(lease=comparison_lease); db.commit()

        installed_before_upgrade = service.registry.get_installed_dlc("dbfox.ecommerce")
        assert installed_before_upgrade is not None and installed_before_upgrade.desired_enabled
        upgraded = initialize_runtime_snapshot(storage_root=service.storage_root, builtin_modules=True)
        assert "dbfox.ecommerce" in upgraded.retired_dlc_ids
        assert all(item.owner_id != "dbfox.ecommerce" for item in upgraded.tools)
        assert all(item.dlc_id != "dbfox.ecommerce" for item in upgraded.active_dlcs)
        assert service.registry.get_installed_dlc("dbfox.ecommerce") == installed_before_upgrade
        with factory() as db:
            reopened = api_project_artifact("commerce-project", report.id, db)
            assert reopened.model_dump(mode="json") == report.model_dump(mode="json")
    finally:
        set_active_runtime_snapshot(previous)
        metadata_engine.dispose()
