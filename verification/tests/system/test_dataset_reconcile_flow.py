"""Real Data tool worker and Artifact API. Only model tool selection is scripted."""
from __future__ import annotations

from hashlib import sha256
import json

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from engine.agent.references import ConversationInputReference
from engine.agent.repositories.artifact import ArtifactRepository
from engine.agent.repositories.session import SessionRepository
from engine.agent.resource_refs import RequestedResourceRef, load_resource_refs
from engine.attachments import ATTACHMENT_RESOURCE_KIND, AttachmentService
from engine.models import AgentEvidenceRecord, AgentRun, AgentToolInvocation, Project
from engine.runtime_composition import (
    active_runtime_snapshot, authorize_conversation_resources, build_product_harness, initialize_runtime_snapshot,
)
from engine.tools.runtime import ToolKey
from verification.testkit.scripted_provider import tool_call_events


class _Script:
    def __init__(self, registry, attachment):
        self.registry = registry
        self.outputs = {}
        self.calls = self._flow(attachment)
        self.pending = None

    def stream(self, *, messages, tools, **_kwargs):
        searches = {i["call_id"] for i in messages
                    if i.get("type") == "function_call" and i["name"] == "tool_search"}
        for item in messages:
            if item.get("type") == "function_call_output" and item["call_id"] not in searches:
                self.outputs[item["call_id"]] = json.loads(item["output"])
        call_id, tool, args = self.pending or next(self.calls)
        wire = self.registry.provider_name_for_key(ToolKey(
            owner_id="dbfox.core" if tool == "submit_answer" else "dbfox.data", local_name=tool,
        ))
        names = {item["name"] for item in tools}
        if wire not in names and self.pending is None:
            assert "tool_search" in names
            self.pending = call_id, tool, args
            yield from tool_call_events(call_id="find_" + call_id, tool_name="tool_search",
                                        arguments={"query": tool, "limit": 1})
            return
        assert wire in names
        self.pending = None
        yield from tool_call_events(call_id=call_id, tool_name=wire, arguments=args)

    def facts(self, step):
        result = self.outputs[step]
        assert result["status"] == "succeeded", result
        return result["facts"]

    def _query(self, name, database_id, sql):
        yield name + "-check", "sql_validate", {"database_id": database_id, "sql": sql}
        yield name, "sql_execute_readonly", {
            "database_id": database_id,
            "validation_artifact_id": self.facts(name + "-check")["validation_artifact_id"],
        }

    def _flow(self, attachment):
        yield "prepare", "tabular_file_prepare", {"attachment_id": attachment}
        yield from self._query("input", self.facts("prepare")["database_id"],
                               "SELECT event_id, sku, CAST(amount AS DECIMAL(38,8)) AS amount "
                               "FROM main.data ORDER BY __source_row")
        yield "capture", "dataset_materialize", {"result_artifact_id": self.facts("input")["artifact_id"]}
        parent = self.facts("capture")
        yield "python", "dataset_reconcile", {
            "database_id": parent["database_id"], "resource_version": parent["resource_version"],
            "record_column": "event_id", "group_column": "sku", "value_column": "amount",
        }
        yield from self._query("output", self.facts("python")["database_id"],
                               "SELECT group_key, input_rows, duplicate_rows, missing_values, total "
                               "FROM main.data ORDER BY group_key")
        summary = self.facts("output")["rows"]
        yield "answer", "submit_answer", {"parts": [{
            "text": f"快照内按事件去重后，{summary[0]['group_key']} 的合计为 {summary[0]['total']}。",
            "citations": [self.facts("output")["artifact_id"]],
        }]}


def test_attachment_to_verified_sql_to_python_dataset_to_queried_artifact(db_session, tmp_path, monkeypatch):
    from engine.main import app, LOCAL_SECURE_TOKEN

    runtime = tmp_path / "runtime"
    factory = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)
    monkeypatch.setenv("DBFOX_RUNTIME_DIR", str(runtime))
    monkeypatch.setenv("DBFOX_DATABASE_URL", str(db_session.get_bind().url))
    monkeypatch.setenv("DBFOX_PRODUCT_RUNTIME", "1")
    monkeypatch.setattr("engine.runtime_composition.SessionLocal", factory)
    monkeypatch.setattr("engine.db.SessionLocal", factory)
    monkeypatch.setattr("engine.runtime_composition._ACTIVE_RUNTIME_SNAPSHOT", active_runtime_snapshot())
    snapshot = initialize_runtime_snapshot(runtime / "dlcs", builtin_modules=True)
    assert not snapshot.activation_failures

    db_session.add(Project(id="flow-project", name="按编号汇总"))
    db_session.flush()
    repo = SessionRepository(db_session)
    owner = repo.create(project_id="flow-project", title="原会话").id
    foreign = repo.create(project_id="flow-project", title="另一会话").id
    db_session.commit()

    # The correction is deliberately beyond the provider's 20-row preview.
    data = ("event_id,sku,amount\n" + "a,0007,123456789012345678901234567890.12345678\n" * 21
            + "b,0007,-0.00000001\nc,7,\n").encode()
    api = TestClient(app, headers={"X-Local-Token": LOCAL_SECURE_TOKEN})
    response = api.post(f"/api/v1/conversations/{owner}/attachments", content=data, headers={
        "X-File-Name": "audit.csv", "X-Upload-Key": "reconcile-test",
    })
    assert response.status_code == 201, response.text
    attachment = response.json()
    identifier = attachment["id"]
    reference = ConversationInputReference(
        label=attachment["display_name"],
        object={"kind": ATTACHMENT_RESOURCE_KIND, "id": identifier, "version": attachment["content_sha256"]},
    )
    refs = authorize_conversation_resources(
        db_session, owner, [RequestedResourceRef(kind=ATTACHMENT_RESOURCE_KIND, id=identifier)], snapshot=snapshot,
    )
    admission = repo.admit(
        session_id=owner, references=(reference,), resource_refs=refs, content="按事件去重，核对每个编号的金额。",
        idempotency_key="reconcile", llm_credential_id="scripted", api_base=None, model_name="scripted",
        request_payload={"answer_requirements": {"evidence": "when_observed"}},
    )
    attachments = AttachmentService(db_session)
    attachments.admit(owner, admission.input_id, (reference,))
    lease = repo.claim(session_id=owner, owner="reconcile-test", ttl_seconds=240)
    assert lease
    repo.promote_next_input(lease=lease)
    db_session.commit()
    loop = build_product_harness(session_factory=factory, snapshot=snapshot)
    script = _Script(loop.registry, identifier)
    from verification.testkit.pi_provider import pi_provider
    try:
        with pi_provider(script):
            loop.execute(lease=lease, run_id=admission.run_id)
    finally:
        loop.close()

    db_session.expire_all()
    run = db_session.get(AgentRun, admission.run_id)
    assert run.status == "completed", (run.result_json, script.outputs)
    calls = {c.provider_call_id.split("|", 1)[0]: c for c in db_session.scalars(
        select(AgentToolInvocation).where(AgentToolInvocation.run_id == run.id)
    )}
    assert len(calls) == 8 and all(c.status == "succeeded" for c in calls.values())
    assert len(script.facts("input")["rows"]) == 20
    parent = script.facts("capture")
    derived = script.facts("python")
    assert parent["row_count"] == 23 and derived["row_count"] == 2
    assert "rows" not in derived and "12345678901234567890" not in json.dumps(derived)
    assert derived["source"]["input_rows"] == 23
    assert [r.model_dump() for r in load_resource_refs(calls["python"].resource_refs_json)] == [
        derived["source"]["resource"]
    ]
    rows = script.facts("output")["rows"]
    assert rows == [
        {"group_key": "0007", "input_rows": "22", "duplicate_rows": "20", "missing_values": "0",
         "total": "123456789012345678901234567890.12345677"},
        {"group_key": "7", "input_rows": "1", "duplicate_rows": "0", "missing_values": "1", "total": None},
    ]
    artifacts = ArtifactRepository(db_session)
    output = artifacts.get(script.facts("output")["artifact_id"])
    captured = artifacts.get(parent["snapshot_artifact_id"])
    assert output.payload["source"] == derived["source"]
    assert output.payload["source"]["input_sha256"] == captured.payload["sha256"]
    assert output.payload["source"]["result_artifact_id"] == script.facts("input")["artifact_id"]
    assert output.payload["source"]["sql_artifact_id"] == script.facts("input-check")["validation_artifact_id"]
    assert output.resource_refs[0].version == derived["resource_version"]
    assert output.resource_refs[0].id == derived["database_id"]
    assert db_session.scalar(select(AgentEvidenceRecord).where(AgentEvidenceRecord.run_id == run.id)).artifact_id == output.id
    assert attachments.path(identifier).read_bytes() == data
    assert sha256(data).hexdigest() == attachment["content_sha256"]

    # Drop the active Data objects, then reopen through the actual DataFrame endpoint.
    reopened = initialize_runtime_snapshot(runtime / "dlcs", builtin_modules=True)
    assert not reopened.activation_failures

    def page(session):
        return api.post(f"/api/v1/artifacts/{output.id}/representations/dbfox.dataframe.v1/read",
                        params={"session_id": session}, json={"operation": "page", "parameters": {}})

    result = page(owner)
    assert result.status_code == 200, result.text
    columns = {field["name"]: field["values"] for field in result.json()["payload"]["fields"]}
    assert columns["group_key"] == ["0007", "7"] and columns["total"] == [rows[0]["total"], None]
    assert page(foreign).status_code == 404
    attachments.path(identifier).write_bytes(b"synthetic changed source")
    assert page(owner).status_code == 409
    api.close()
