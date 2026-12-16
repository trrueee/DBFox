"""A non-commerce task through the production RunLoop and three real sources."""

from __future__ import annotations

import asyncio
from contextlib import closing
import csv
from hashlib import sha256
import json
import os
import sqlite3
import subprocess
import sys
from uuid import uuid4

import pytest
from fastapi import HTTPException
from openpyxl import Workbook
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from engine.agent.references import ConversationInputReference
from engine.agent.repositories.artifact import ArtifactRepository
from engine.agent.repositories.session import SessionRepository
from engine.agent.resource_refs import RequestedResourceRef, load_resource_refs
from engine.api.agent_results import api_artifact_representation_read, api_artifact_representation_stream
from engine.attachments import ATTACHMENT_RESOURCE_KIND, AttachmentService
from engine.dlc.api import DlcOperationContext
from engine.models import AgentEvidenceRecord, AgentObservationRecord, AgentRun, AgentToolInvocation, Project
from engine.representation import ArtifactRepresentationRequest
from engine.runtime_composition import (
    active_runtime_snapshot,
    authorize_conversation_resources,
    build_product_harness,
    initialize_runtime_snapshot,
)
from engine.security import credential_vault
from engine.security.credential_vault import CredentialKind, InMemoryCredentialVault
from engine.tools.runtime import ToolKey
from verification.testkit.scripted_provider import tool_call_events

DATABASE_KIND = "dbfox.data.database"
WORKSPACE_KIND = "dbfox.workspace.root"


@pytest.fixture(params=["sqlite", pytest.param("mysql", marks=pytest.mark.integration)])
def release_database(request, tmp_path, monkeypatch):
    if request.param == "sqlite":
        database_path = tmp_path / "releases.db"

        def connect():
            return sqlite3.connect(database_path)

        profile = {"provider": "sqlite", "initial_database_name": str(database_path)}
        placeholder = "?"
    else:
        if os.getenv("DBFOX_RUN_MYSQL_CONTRACT") != "1":
            pytest.skip("Set DBFOX_RUN_MYSQL_CONTRACT=1 with an isolated MySQL test database")
        import pymysql

        password = os.getenv("DBFOX_BENCH_MYSQL_PASSWORD")
        if not password:
            pytest.fail("DBFOX_BENCH_MYSQL_PASSWORD is required for the isolated MySQL fixture")
        settings = {
            "host": os.getenv("DBFOX_BENCH_MYSQL_HOST", "127.0.0.1"),
            "port": int(os.getenv("DBFOX_BENCH_MYSQL_PORT", "3306")),
            "user": os.getenv("DBFOX_BENCH_MYSQL_USER", "dbfox_bench"),
            "database": os.getenv("DBFOX_BENCH_MYSQL_DATABASE", "dbfox_bench"),
        }

        def connect():
            return pymysql.connect(**settings, password=password, connect_timeout=5)

        vault = InMemoryCredentialVault()
        monkeypatch.setattr(credential_vault, "_application_vault", vault)
        profile = {
            "provider": "mysql", "host": settings["host"], "port": settings["port"],
            "username": settings["user"], "initial_database_name": settings["database"],
            "password_credential_ref": vault.put(kind=CredentialKind.DATASOURCE_PASSWORD, secret=password),
        }
        placeholder = "%s"

    table = f"release_review_{uuid4().hex}"
    with closing(connect()) as database, closing(database.cursor()) as cursor:
        cursor.execute(f"CREATE TABLE {table} (release_id VARCHAR(12) PRIMARY KEY, status VARCHAR(12) NOT NULL)")
        cursor.executemany(f"INSERT INTO {table} VALUES ({placeholder}, {placeholder})", [("R17", "ready"), ("R18", "hold")])
        database.commit()

    def change_release_status():
        with closing(connect()) as database, closing(database.cursor()) as cursor:
            cursor.execute(f"UPDATE {table} SET status = 'hold' WHERE release_id = 'R17'")
            database.commit()

    try:
        yield profile, table, change_release_status
    finally:
        if request.param == "mysql":
            with closing(connect()) as database, closing(database.cursor()) as cursor:
                cursor.execute(f"DROP TABLE {table}")
                database.commit()


class ReleaseReviewProvider:
    """Script tool selection, deriving the report and citations from received observations."""

    def __init__(self, registry, table):
        self.registry = registry
        self.table = table
        self.outputs = {}
        self.calls = self._release_review()

    def stream(self, *, messages, tools, **_kwargs):
        for item in messages:
            if item.get("type") == "function_call_output":
                self.outputs[item["call_id"]] = json.loads(item["output"])
        call = next(self.calls, None)
        assert call is not None, {name: output for name, output in self.outputs.items() if output["status"] != "succeeded"}
        step, owner, name, arguments = call
        wire = self.registry.provider_name_for_key(ToolKey(owner_id=owner, local_name=name))
        assert wire in {tool["name"] for tool in tools}
        yield from tool_call_events(call_id=step, tool_name=wire, arguments=arguments)

    def _facts(self, step):
        observation = self.outputs[step]
        assert observation["status"] == "succeeded", observation
        return observation["facts"]

    def _release_review(self):
        yield "discover", "dbfox.core", "project_resource_search", {}
        discovered = {item["kind"]: item for item in self._facts("discover")["resources"]}
        database = discovered[DATABASE_KIND]["id"]
        attachment = discovered[ATTACHMENT_RESOURCE_KIND]["id"]
        yield "validate-release", "dbfox.data", "sql_validate", {
            "database_id": database, "sql": f"SELECT status FROM {self.table} WHERE release_id = 'R17'",
        }
        yield "database", "dbfox.data", "sql_execute_readonly", {
            "database_id": database, "validation_artifact_id": self._facts("validate-release")["validation_artifact_id"],
        }
        yield "capture", "dbfox.data", "dataset_materialize", {
            "result_artifact_id": self.outputs["database"]["artifact_ids"][0],
        }
        dataset = self._facts("capture")["database_id"]
        snapshot = self.outputs["capture"]["artifact_ids"][0]
        yield "validate-dataset", "dbfox.data", "sql_validate", {
            "database_id": dataset, "sql": "SELECT status FROM main.data",
        }
        yield "query-dataset", "dbfox.data", "sql_execute_readonly", {
            "database_id": dataset, "validation_artifact_id": self._facts("validate-dataset")["validation_artifact_id"],
        }
        yield "visualize-dataset", "dbfox.visualization", "visualization_create", {
            "title": "R17 发布状态", "insight": "记录一次发布状态的查询结果。",
            "source": {"kind": "artifact", "artifactId": snapshot},
            "blocks": [{"id": "status", "kind": "chart", "spec": {"data": {"name": "dbfox_source"}, "mark": "bar", "encoding": {
                "x": {"field": "status", "type": "nominal"}, "y": {"aggregate": "count", "type": "quantitative"},
            }}}],
        }
        yield "find-notes", "dbfox.workspace", "file_search", {"query": "R17-notes"}
        yield "notes", "dbfox.workspace", "file_read", {
            "path": self._facts("find-notes")["matches"][0]["path"], "line_range": {"start": 2, "end": 2},
        }
        yield "inspect-roster", "dbfox.data", "workbook_inspect", {"attachment_id": attachment}
        yield "prepare-roster", "dbfox.data", "workbook_prepare", {
            "attachment_id": attachment, "sheet": "Roster", "header_row": 1,
        }
        workbook = self._facts("prepare-roster")["database_id"]
        yield "validate-roster", "dbfox.data", "sql_validate", {
            "database_id": workbook, "sql": "SELECT operator FROM data WHERE release_id = 'R17'",
        }
        yield "roster", "dbfox.data", "sql_execute_readonly", {
            "database_id": workbook, "validation_artifact_id": self._facts("validate-roster")["validation_artifact_id"],
        }
        yield "report", "dbfox.core", "submit_answer", {"parts": [
            {"text": f"R17 的发布状态为 {self._facts('database')['rows'][0]['status']}。\n",
             "citations": self.outputs["database"]["artifact_ids"]},
            {"text": self._facts("notes")["content"], "citations": self.outputs["notes"]["artifact_ids"]},
            {"text": f"值班人为 {self._facts('roster')['rows'][0]['operator']}。",
             "citations": self.outputs["roster"]["artifact_ids"]},
        ]}


def test_release_review_uses_database_project_and_shared_file_in_one_run(db_session, tmp_path, monkeypatch, release_database):
    profile, table, change_release_status = release_database
    factory = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)
    runtime = tmp_path / "runtime"
    monkeypatch.setenv("DBFOX_RUNTIME_DIR", str(runtime))
    monkeypatch.setenv("DBFOX_DATABASE_URL", str(db_session.get_bind().url))
    monkeypatch.setenv("DBFOX_PRODUCT_RUNTIME", "1")
    monkeypatch.setattr("engine.runtime_composition.SessionLocal", factory)
    monkeypatch.setattr("engine.runtime_composition._ACTIVE_RUNTIME_SNAPSHOT", active_runtime_snapshot())
    snapshot = initialize_runtime_snapshot(runtime / "dlcs", builtin_modules=True)
    assert not snapshot.activation_failures

    project = "release-review"
    db_session.add(Project(id=project, name="发布核对"))
    db_session.flush()
    sessions = SessionRepository(db_session)
    conversation = sessions.create(project_id=project, title="发布核对")
    other = sessions.create(project_id=project, title="另一会话")
    db_session.commit()

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    notes = workspace / "R17-notes.md"
    cited_line = "发布前需核对数据库备份。\r\n"
    notes.write_bytes(("# R17 发布清单\r\n" + cited_line + "联系林岚。\r\n").encode("utf-8"))

    def configure(owner, operation, values):
        registered = snapshot.get_operation(owner, operation)
        assert registered is not None
        spec = registered.spec
        return spec.handler(
            spec.input_model.model_validate(values),
            DlcOperationContext(dlc_id=owner, operation_name=operation, project_id=project),
        )

    database_id = configure("dbfox.data", "profiles.create", {
        "name": "发布记录", "environment": "test", "is_read_only": True, **profile,
    }).databases[0].id
    binding = configure("dbfox.workspace", "binding.create", {"root_path": str(workspace)})
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Roster"
    for row in (("release_id", "operator"), ("R17", "林岚"), ("R18", "陈昕")):
        sheet.append(row)
    uploaded = tmp_path / "roster.xlsx"
    workbook.save(uploaded)
    workbook.close()
    roster_bytes = uploaded.read_bytes()
    attachment_service = AttachmentService(db_session)

    def share(conversation_id, title):
        temporary = runtime / f"{title}.upload"
        temporary.write_bytes(roster_bytes)
        attachment = attachment_service.publish(
            conversation_id, temporary=temporary, name=f"{title}.xlsx", size=len(roster_bytes),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            digest=sha256(roster_bytes).hexdigest(), key=title,
        )
        return ConversationInputReference(
            label=attachment.display_name,
            object={"kind": ATTACHMENT_RESOURCE_KIND, "id": attachment.id, "version": attachment.content_sha256},
        )

    def admit(conversation_id, reference, requested, content):
        refs = authorize_conversation_resources(db_session, conversation_id, requested, snapshot=snapshot)
        admitted = sessions.admit(
            session_id=conversation_id, references=(reference,), resource_refs=refs, content=content,
            idempotency_key=f"review-{conversation_id}", llm_credential_id="scripted", api_base=None,
            model_name="scripted", request_payload={"answer_requirements": {"evidence": "when_observed"}},
        )
        attachment_service.admit(conversation_id, admitted.input_id, (reference,))
        return admitted

    foreign = share(other.id, "foreign-roster")
    admit(other.id, foreign, [RequestedResourceRef(kind=ATTACHMENT_RESOURCE_KIND, id=foreign.object.id)], "登记附件")
    source = share(conversation.id, "release-roster")
    admitted = admit(conversation.id, source, [
        RequestedResourceRef(kind=DATABASE_KIND, id=database_id),
        RequestedResourceRef(kind=WORKSPACE_KIND, id=binding.id),
        RequestedResourceRef(kind=ATTACHMENT_RESOURCE_KIND, id=source.object.id),
    ], "核对 R17 的发布状态、项目中的变更说明和本会话共享表上的值班人，逐条引用来源。")
    lease = sessions.claim(session_id=conversation.id, owner="release-review-test", ttl_seconds=240)
    assert lease is not None
    sessions.promote_next_input(lease=lease)
    db_session.commit()

    loop = build_product_harness(session_factory=factory, snapshot=snapshot)
    provider = ReleaseReviewProvider(loop.registry, table)
    from verification.testkit.pi_provider import pi_provider
    try:
        with pi_provider(provider):
            loop.execute(lease=lease, run_id=admitted.run_id)
    finally:
        loop.close()

    db_session.expire_all()
    run = db_session.get(AgentRun, admitted.run_id)
    assert run.status == "completed", run.result_json
    assert {(item["kind"], item["id"]) for item in provider.outputs["discover"]["facts"]["resources"]} == {
        (DATABASE_KIND, database_id), (WORKSPACE_KIND, binding.id), (ATTACHMENT_RESOURCE_KIND, source.object.id),
    }
    assert foreign.object.id not in json.dumps(provider.outputs)
    calls = {item.provider_call_id.split("|", 1)[0]: item for item in db_session.scalars(
        select(AgentToolInvocation).where(AgentToolInvocation.run_id == run.id),
    )}
    assert len(calls) == 14 and all(item.status == "succeeded" for item in calls.values())
    assert {ref.canonical() for ref in load_resource_refs(calls["database"].resource_refs_json)} == {(DATABASE_KIND, database_id)}
    assert {ref.canonical() for ref in load_resource_refs(calls["notes"].resource_refs_json)} == {(WORKSPACE_KIND, binding.id)}
    assert {ref.canonical() for ref in load_resource_refs(calls["prepare-roster"].resource_refs_json)} == {
        (ATTACHMENT_RESOURCE_KIND, source.object.id),
    }

    expected = {provider.outputs[step]["artifact_ids"][0] for step in ("database", "notes", "roster")}
    evidence = db_session.scalars(select(AgentEvidenceRecord).where(AgentEvidenceRecord.run_id == run.id)).all()
    assert {item.artifact_id for item in evidence} == expected
    notes_artifact_id = provider.outputs["notes"]["artifact_ids"][0]
    notes_evidence = next(item for item in evidence if item.artifact_id == notes_artifact_id)
    answer = json.loads(run.result_json)["answer"]
    assert all(text in answer["text"] for text in ("ready", "发布前需核对数据库备份", "林岚"))
    artifacts = {item.id: item for item in ArtifactRepository(db_session).list_for_run(run.id)}
    notes_artifact = artifacts[notes_evidence.artifact_id]
    assert notes_artifact.schema_version == 2
    assert notes_artifact.payload["lineRange"] == {"start": 2, "end": 2}
    assert provider.outputs["notes"]["facts"]["content"] == cited_line

    def read_cited_lines(session_id=conversation.id, **parameters):
        return api_artifact_representation_read(
            notes_evidence.artifact_id, "dbfox.workspace.file.v1",
            ArtifactRepresentationRequest(operation="read", parameters=parameters),
            db=db_session, session_id=session_id,
        )

    async def download(artifact_id, representation, operation, expected_name=None):
        response = api_artifact_representation_stream(
            artifact_id, representation, ArtifactRepresentationRequest(operation=operation),
            db=db_session, session_id=conversation.id,
        )
        if expected_name is not None:
            assert expected_name in response.headers["content-disposition"]
        chunks = [chunk.encode() if isinstance(chunk, str) else chunk async for chunk in response.body_iterator]
        return b"".join(chunks)

    excerpt = read_cited_lines()
    assert excerpt.payload["content"] == cited_line
    assert not excerpt.payload["content_truncated"]
    assert excerpt.source_fingerprint == notes_artifact.payload["sha256"]
    assert asyncio.run(download(
        notes_artifact.id, "dbfox.workspace.file.v1", "download", expected_name="R17-notes-L2-2.md",
    )) == cited_line.encode("utf-8")
    with pytest.raises(HTTPException) as foreign_notes:
        read_cited_lines(other.id)
    assert foreign_notes.value.status_code == 404
    with pytest.raises(HTTPException) as widened_notes:
        read_cited_lines(offset=0)
    assert widened_notes.value.status_code == 400
    notes.write_bytes(b"changed\r\n")
    with pytest.raises(HTTPException) as changed_notes:
        read_cited_lines()
    assert changed_notes.value.status_code == 409
    database_result = artifacts[provider.outputs["database"]["artifact_ids"][0]]
    dataset_snapshot = artifacts[provider.outputs["capture"]["artifact_ids"][0]]
    assert dataset_snapshot.type == "dbfox.data.snapshot" and dataset_snapshot.schema_version == 2
    assert dataset_snapshot.payload["sourceResultArtifactId"] == database_result.id
    assert dataset_snapshot.payload["queryFingerprint"] == database_result.payload["queryFingerprint"]
    assert dataset_snapshot.payload["retention"] == "session"
    assert provider.outputs["query-dataset"]["facts"]["rows"] == [{"status": "ready"}]
    assert provider.outputs["visualize-dataset"]["facts"]["source_artifact_id"] == dataset_snapshot.id
    roster_result = artifacts[provider.outputs["roster"]["artifact_ids"][0]]
    assert roster_result.payload["source"]["attachment_id"] == source.object.id
    assert roster_result.payload["source"]["content_sha256"] == source.object.version

    def result_page(artifact_id, session_id=conversation.id):
        return api_artifact_representation_read(
            artifact_id, "dbfox.dataframe.v1", ArtifactRepresentationRequest(operation="page"),
            db=db_session, session_id=session_id,
        )

    uploaded.write_bytes(b"the user replaced the original after sharing it")
    assert result_page(roster_result.id).payload["fields"][0]["values"] == ["林岚"]
    with pytest.raises(HTTPException) as wrong_conversation:
        result_page(roster_result.id, other.id)
    assert wrong_conversation.value.status_code == 404

    observation = db_session.scalar(select(AgentObservationRecord).where(
        AgentObservationRecord.tool_invocation_id == calls["database"].id,
    ))
    observed_output = observation.model_output_json
    change_release_status()
    live = result_page(database_result.id)
    assert live.consistency == "live_reexecution"
    assert live.payload["fields"][0]["values"] == ["hold"]
    captured = result_page(dataset_snapshot.id)
    assert captured.consistency == "durable_snapshot"
    assert captured.payload["fields"][0]["values"] == ["ready"]
    for forbidden in (None, other.id):
        with pytest.raises(HTTPException) as error:
            result_page(dataset_snapshot.id, forbidden)
        assert error.value.status_code == 404

    csv_export = workspace / "review-export.csv"
    csv_export.write_bytes(asyncio.run(download(dataset_snapshot.id, "dbfox.dataframe.v1", "export.csv")))
    with csv_export.open(newline="", encoding="utf-8") as stream:
        assert list(csv.DictReader(stream)) == [{"status": "ready"}]
    parquet_export = workspace / "review-export.parquet"
    parquet_export.write_bytes(asyncio.run(download(dataset_snapshot.id, "dbfox.dataframe.v1", "export.parquet")))
    process = subprocess.run(
        [sys.executable, "-c", "import duckdb; print(duckdb.read_parquet('review-export.parquet').fetchall())"],
        cwd=workspace, capture_output=True, text=True, check=True, timeout=15,
    )
    assert process.stdout.strip() == "[('ready',)]"
    db_session.refresh(observation)
    assert observation.model_output_json == observed_output
    assert "ready" in json.loads(db_session.get(AgentRun, run.id).result_json)["answer"]["text"]


class GeneratedAnalysisProvider(ReleaseReviewProvider):
    def _release_review(self):
        yield "discover", "dbfox.core", "project_resource_search", {}
        database = next(item["id"] for item in self._facts("discover")["resources"] if item["kind"] == DATABASE_KIND)
        yield "validate", "dbfox.data", "sql_validate", {
            "database_id": database, "sql": f"SELECT status FROM {self.table} ORDER BY release_id",
        }
        yield "result", "dbfox.data", "sql_execute_readonly", {
            "database_id": database, "validation_artifact_id": self._facts("validate")["validation_artifact_id"],
        }
        yield "capture", "dbfox.data", "dataset_materialize", {
            "result_artifact_id": self.outputs["result"]["artifact_ids"][0],
        }
        source = self.outputs["capture"]["artifact_ids"][0]
        yield "inspect", "dbfox.data", "result_inspect", {"result_artifact_id": source, "page": 1, "page_size": 20}
        self._facts("inspect")
        yield "surface", "dbfox.visualization", "generated_surface_create", {
            "surface": "review", "title": "发布状态分析", "source": source, "version": 1, "columns": 2,
            "nodes": [
                {"type": "select", "id": "selector", "title": "筛选状态", "field": "status"},
                {"type": "count", "id": "total", "title": "当前结果数量", "where": "selector"},
                {"type": "bars", "id": "frequency", "title": "状态次数", "field": "status", "where": "selector"},
                {"type": "table", "id": "records", "title": "详情", "fields": ["status"], "where": "selector"},
            ],
        }
        self._facts("surface")
        layout = self.outputs["surface"]["artifact_ids"][0]
        yield "answer", "dbfox.core", "submit_answer", {"parts": [
            {"text": "一次查询得到两条发布记录。", "citations": [self.outputs["result"]["artifact_ids"][0], source]},
            {"text": "\n\n{{artifact:" + layout + "}}", "citations": []},
        ]}


def test_generated_analysis_publishes_a_reopenable_surface(db_session, tmp_path, monkeypatch, release_database):
    profile, table, change_release_status = release_database
    factory = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)
    runtime = tmp_path / "runtime"
    monkeypatch.setenv("DBFOX_RUNTIME_DIR", str(runtime))
    monkeypatch.setenv("DBFOX_DATABASE_URL", str(db_session.get_bind().url))
    monkeypatch.setenv("DBFOX_PRODUCT_RUNTIME", "1")
    monkeypatch.setattr("engine.runtime_composition.SessionLocal", factory)
    monkeypatch.setattr("engine.runtime_composition._ACTIVE_RUNTIME_SNAPSHOT", active_runtime_snapshot())
    installed = initialize_runtime_snapshot(runtime / "dlcs", builtin_modules=True)
    assert not installed.activation_failures

    project = "generated-analysis"
    db_session.add(Project(id=project, name="发布数据分析"))
    db_session.flush()
    sessions = SessionRepository(db_session)
    conversation = sessions.create(project_id=project, title="发布状态分析")
    db_session.commit()
    create = installed.get_operation("dbfox.data", "profiles.create").spec
    database = create.handler(create.input_model.model_validate({
        "name": "发布记录", "environment": "test", "is_read_only": True, **profile,
    }), DlcOperationContext(dlc_id="dbfox.data", operation_name="profiles.create", project_id=project)).databases[0]
    refs = authorize_conversation_resources(db_session, conversation.id, [
        RequestedResourceRef(kind=DATABASE_KIND, id=database.id),
    ], snapshot=installed)
    admitted = sessions.admit(
        session_id=conversation.id, resource_refs=refs, content="生成可筛选的发布状态分析界面。",
        idempotency_key="generated-analysis", llm_credential_id="scripted", api_base=None,
        model_name="scripted", request_payload={"answer_requirements": {"evidence": "when_observed"}},
    )
    lease = sessions.claim(session_id=conversation.id, owner="generated-analysis-test", ttl_seconds=240)
    assert lease is not None
    sessions.promote_next_input(lease=lease)
    db_session.commit()
    loop = build_product_harness(session_factory=factory, snapshot=installed)
    provider = GeneratedAnalysisProvider(loop.registry, table)
    from verification.testkit.pi_provider import pi_provider
    try:
        with pi_provider(provider):
            loop.execute(lease=lease, run_id=admitted.run_id)
    finally:
        loop.close()
    db_session.expire_all()
    run = db_session.get(AgentRun, admitted.run_id)
    assert run.status == "completed", run.result_json
    artifacts = {item.id: item for item in ArtifactRepository(db_session).list_for_run(run.id)}
    source = artifacts[provider.outputs["capture"]["artifact_ids"][0]]
    view = artifacts[provider.outputs["surface"]["artifact_ids"][0]]
    assert view.type == "dbfox.visualization.generated_surface"
    assert view.payload["source"] == source.id and view.payload["version"] == source.version
    assert view.payload["nodes"][3]["fields"] == ["status"]
    assert view.relations[0].artifact_id == source.id and view.resource_refs == source.resource_refs
    assert "{{artifact:" + view.id + "}}" in json.loads(run.result_json)["answer"]["text"]

    # Reopening the view still reads the original snapshot rather than executing
    # the source query again, even after the authoritative source has changed.
    change_release_status()
    read = api_artifact_representation_read(
        source.id, "dbfox.dataframe.v1", ArtifactRepresentationRequest(operation="page"),
        db=db_session, session_id=conversation.id,
    )
    assert read.consistency == "durable_snapshot"
    assert read.payload["fields"][0]["values"] == ["ready", "hold"]
