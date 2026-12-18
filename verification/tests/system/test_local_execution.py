"""Windows processes and real Tool Runtime; only the model boundary is scripted."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.orm import sessionmaker

from dlcs.dbfox_data.backend.sql.execution.csv_export import CsvExportService
from engine.agent.artifact import artifact_payload_contracts
from engine.agent.repositories.approval import ApprovalRepository
from engine.agent.repositories.artifact import ArtifactRepository
from engine.agent.repositories.session import SessionRepository
from engine.dlc.api import DlcOperationContext
from engine.local_execution.broker import LocalExecutionBroker, supported
from engine.local_execution.command import ExecutionError
from engine.local_execution.contracts import ACTIVE_STATES, ExecutionScope, StartInput
from engine.local_execution.records import LocalExecutionJob, LocalExecutionLog
from engine.local_execution.representation import LOG_REPRESENTATION, RESULT_ARTIFACT
from engine.models import AgentApproval, AgentRun, AgentSession, AgentToolInvocation, Project
from engine.representation import ArtifactRepresentationContext, ArtifactRepresentationError, ArtifactRepresentationRequest
from engine.runtime_composition import (
    active_runtime_snapshot, authorize_artifact_session_resources, build_product_harness, build_product_tool_registry, compose_local_execution,
    initialize_runtime_snapshot, set_active_runtime_snapshot,
)
from engine.tools.runtime import ToolKey
from verification.support.metadata import create_migrated_metadata_engine
from verification.tests.integration.stream_fixtures import final_turn, tool_turn
from verification.tests.system.test_system_dlc_bootstrap import _workspace_bundle

pytestmark = pytest.mark.skipif(not supported(), reason="Managed execution targets Windows 11 x64")


class WorkspaceScript:
    """Request the published workspace contracts when a scenario tests them directly."""

    pending = None

    def dispatch(self, call_id, wire, arguments, tools):
        names = {t["name"] for t in tools}
        if wire not in names and wire != "unavailable_function":
            assert self.pending is None and "tool_search" in names
            self.pending = call_id, wire, arguments
            yield from tool_turn("load-" + call_id, "tool_search", {"query": wire.split("__")[-1], "limit": 1})
            return
        self.pending = None
        yield from tool_turn(call_id, wire, arguments)

    def stream(self, *, messages, tools, **kwargs):
        if self.pending:
            yield from self.dispatch(*self.pending, tools)
            return
        messages = [m for m in messages if not str(m.get("call_id")).startswith("load-")]
        yield from self.advance(messages=messages, tools=tools, **kwargs)


@pytest.fixture
def workbench(tmp_path, monkeypatch):
    previous = active_runtime_snapshot()
    registry = artifact_payload_contracts
    saved_contracts, saved_frozen = registry._contracts, registry._frozen
    registry._contracts = {key: value for key, value in saved_contracts.items() if not key[0].startswith("dbfox.workspace.")}
    registry._frozen = False
    runtime = tmp_path / "runtime"
    package_dir, manifest_path = _workspace_bundle(tmp_path)
    monkeypatch.setenv("DBFOX_RUNTIME_DIR", str(runtime))
    monkeypatch.setenv("DBFOX_SYSTEM_DLC_DIR", str(package_dir))
    monkeypatch.setenv("DBFOX_SYSTEM_DLC_MANIFEST", str(manifest_path))
    engine = create_migrated_metadata_engine(tmp_path / "metadata.sqlite")
    sessions = sessionmaker(bind=engine)
    broker = None
    try:
        base = initialize_runtime_snapshot(runtime / "dlcs")
        assert base.active_dlcs[0].system_pinned
        snapshot, broker = compose_local_execution(base, sessions)
        assert broker is not None
        set_active_runtime_snapshot(snapshot)
        project = tmp_path / "Unfamiliar Project"
        project.mkdir()

        def binding(operation, **args):
            spec = snapshot.get_operation("dbfox.workspace", f"binding.{operation}").spec
            return spec.handler(spec.input_model(**args), DlcOperationContext(
                dlc_id="dbfox.workspace", operation_name=f"binding.{operation}", project_id="p",
            ))

        binding("create", root_path=str(project))
        with sessions.begin() as db:
            db.add(Project(id="p", name=project.name))
            db.flush()
            db.add(AgentSession(id="s", project_id="p"))
            ref = snapshot.resource_providers[0](db, "p")[0].to_scope_ref()
        yield sessions, snapshot, broker, project, ExecutionScope("s", ref), binding
    finally:
        if broker is not None:
            broker.close()
        engine.dispose()
        registry._contracts, registry._frozen = saved_contracts, saved_frozen
        set_active_runtime_snapshot(previous)


def _until(check, seconds=12):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if result := check():
            return result
        time.sleep(0.04)
    pytest.fail("Timed out waiting for the observed execution fact")


def _terminal(broker, scope, job_id, seconds=12):
    def observe():
        job = broker.get(scope, job_id)
        return job if job.state not in ACTIVE_STATES else None
    return _until(observe, seconds)


def _start(broker, scope, script, *, invocation=None, resource=None, **input):
    return broker.start(
        scope=scope, run_id="r", invocation_id=invocation or uuid4().hex, approval_id="test-approval",
        input=StartInput(argv=[sys.executable, "-u", "-c", script], **input),
        resource=resource or broker.resolve_workspace(scope.workspace),
        is_approved=lambda _: True, is_cancelled=lambda: False,
    )


def test_real_process_tree_pipes_cursors_duplicate_and_termination(workbench):
    sessions, _, broker, _, scope, _ = workbench
    with sessions.begin() as db:
        db.add(AgentRun(id="r", session_id="s", question="Run two commands", status="running"))
    script = (
        "import subprocess, sys; "
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], "
        "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
        "print('echo=' + sys.stdin.readline().strip()); print('stderr-evidence', file=sys.stderr); sys.exit(7)"
    )
    job = _start(broker, scope, script, invocation="same-invocation", interactive=True)
    assert _start(broker, scope, script, invocation="same-invocation", interactive=True).id == job.id
    other = _start(broker, scope, "print('parallel')")
    assert other.id != job.id
    assert _terminal(broker, scope, other.id).root_exit_code == 0
    assert broker.write(scope, job.id, "hello\n", close=True) == 6
    _until(lambda: broker.get(scope, job.id).root_exit_code == 7)
    waiting = broker.get(scope, job.id)
    assert waiting.state == "running" and waiting.active_processes > 0 and not waiting.output_finalized
    first = broker.page(scope, job.id, 0, 1)
    second = broker.page(scope, job.id, first.next_cursor, 4)
    assert {(chunk.stream, chunk.text.strip()) for chunk in first.chunks + second.chunks} == {
        ("stdout", "echo=hello"), ("stderr", "stderr-evidence"),
    }
    with pytest.raises(ExecutionError, match="unavailable"):
        broker.get(ExecutionScope("another-conversation", scope.workspace), job.id)
    broker.stop(scope, job.id)
    ended = _terminal(broker, scope, job.id)
    assert (ended.state, ended.root_exit_code, ended.active_processes, ended.output_finalized) == ("cancelled", 7, 0, True)
    # Startup recovery preserves recorded output and never starts an old command again.
    with sessions.begin() as db:
        db.get(LocalExecutionJob, job.id).state = "running"
    broker.close()
    restarted = LocalExecutionBroker(sessions, broker.resolve_workspace)
    try:
        recovered = restarted.page(scope, job.id, 0, 4)
        assert recovered.job.state == "interrupted" and recovered.job.active_processes is None
        assert len(recovered.chunks) == 2
    finally:
        restarted.close()


def test_background_run_completion_and_same_path_revocation(workbench):
    sessions, _, broker, project, scope, binding = workbench
    with sessions.begin() as db:
        db.add(AgentRun(id="r", session_id="s", question="Keep one server", status="running"))
    foreground = _start(broker, scope, "import time; time.sleep(60)")
    background = _start(broker, scope, "import time; time.sleep(60)", lifetime="background")
    resource = broker.resolve_workspace(scope.workspace)
    with sessions.begin() as db:
        db.get(AgentRun, "r").status = "completed"
    assert _terminal(broker, scope, foreground.id).reason == "run_completed"
    assert broker.get(scope, background.id).state == "running"
    binding("delete")
    replacement = binding("create", root_path=str(project))
    assert replacement.binding_generation != scope.workspace.version
    with pytest.raises(ValueError, match="revoked"):
        with resource.execution_directory(""):
            pytest.fail("A revoked resource acquired a launch lease")

    def observe():
        with sessions() as db:
            job = db.get(LocalExecutionJob, background.id)
            return job if job.state not in ACTIVE_STATES else None
    ended = _until(observe)
    assert ended.reason == "workspace_revoked" and ended.active_processes == 0
    with pytest.raises(ExecutionError, match="unavailable"):
        broker.get(ExecutionScope("s", scope.workspace.model_copy(update={"version": replacement.binding_generation})), background.id)


def test_rolling_retention_keeps_terminal_output(workbench):
    sessions, _, broker, _, scope, _ = workbench
    with sessions.begin() as db:
        db.add(AgentRun(id="r", session_id="s", question="Produce large logs", status="running"))
    job = _start(broker, scope, "import sys; sys.stdout.buffer.write(b'x' * (9 * 1024 * 1024)); print('DONE')", timeout_seconds=45)
    final = _terminal(broker, scope, job.id, seconds=45)
    assert (final.state, final.root_exit_code, final.output_finalized) == ("exited", 0, True)
    assert final.first_cursor > 1 and final.retained_bytes <= 8 * 1024 * 1024
    assert broker.page(scope, job.id, 0, 1).cursor_expired
    assert "DONE" in "".join(chunk.text for chunk in broker.page(scope, job.id, 0, 2, tail=True).chunks)


def test_timeout_and_launch_failure_have_distinct_states(workbench):
    sessions, _, broker, project, scope, _ = workbench
    with sessions.begin() as db:
        db.add(AgentRun(id="r", session_id="s", question="Check two failure modes", status="running"))
    running = _start(broker, scope, "import time; time.sleep(60)", timeout_seconds=1)
    ended = _terminal(broker, scope, running.id)
    assert (ended.state, ended.reason, ended.active_processes, ended.output_finalized) == (
        "timed_out", "execution_timeout", 0, True,
    )

    invalid = project / "broken.exe"
    invalid.write_bytes(b"not a Windows program")
    with pytest.raises(ExecutionError, match="win32_start_"):
        broker.start(
            scope=scope, run_id="r", invocation_id="invalid-exe", approval_id="invalid-exe-test",
            input=StartInput(argv=[str(invalid)]), resource=broker.resolve_workspace(scope.workspace),
            is_approved=lambda _: True, is_cancelled=lambda: False,
        )
    failed = next(job for job in broker.list_jobs(scope) if job.executable == str(invalid.resolve()))
    assert failed.state == "start_failed" and failed.root_exit_code is None


def test_stdin_rechecks_binding_at_the_write_boundary(workbench, monkeypatch):
    sessions, _, broker, project, scope, binding = workbench
    with sessions.begin() as db:
        db.add(AgentRun(id="r", session_id="s", question="Read input", status="running"))
    job = _start(broker, scope,
                 "import pathlib,sys; value=sys.stdin.readline(); pathlib.Path('received.txt').write_text(value)",
                 interactive=True)
    resource = broker.resolve_workspace(scope.workspace)
    ready, release = Event(), Event()

    class DelayedLease:
        def command_directory(self, path):
            return resource.command_directory(path)

        @contextmanager
        def execution_directory(self, path):
            ready.set()
            assert release.wait(3)
            with resource.execution_directory(path) as directory:
                yield directory

    monkeypatch.setattr(broker, "resolve_workspace", lambda _: DelayedLease())
    with ThreadPoolExecutor(max_workers=1) as executor:
        write = executor.submit(broker.write, scope, job.id, "should-not-arrive\n", close=True)
        try:
            assert ready.wait(1), "stdin never acquired a Workspace lease"
            binding("delete")
            binding("create", root_path=str(project))
        finally:
            release.set()
        with pytest.raises(ExecutionError, match="no stdin was written"):
            write.result(timeout=3)
    assert not (project / "received.txt").exists()


@pytest.mark.parametrize("change,reason", [
    ("failed", "run_failed"), ("cancelling", "run_cancelled"),
    ("cancel_requested", "run_cancelled"), ("deleted", "conversation_removed"),
])
def test_background_jobs_do_not_outlive_failed_or_removed_owners(workbench, change, reason):
    from datetime import UTC, datetime

    sessions, _, broker, _, scope, _ = workbench
    with sessions.begin() as db:
        db.add(AgentRun(id="r", session_id="s", question="Keep background work", status="running"))
    job = _start(broker, scope, "import time; time.sleep(60)", lifetime="background")
    with sessions.begin() as db:
        if change == "deleted":
            db.get(AgentSession, "s").deleted_at = datetime.now(UTC)
        elif change == "cancel_requested":
            db.get(AgentRun, "r").cancel_requested = True
        else:
            db.get(AgentRun, "r").status = change
    ended = _terminal(broker, scope, job.id)
    assert (ended.state, ended.reason, ended.active_processes, ended.output_finalized) == ("cancelled", reason, 0, True)


def test_incomplete_live_utf8_does_not_block_the_other_stream_and_flushes_at_eof(workbench):
    sessions, _, broker, _, scope, _ = workbench
    with sessions.begin() as db:
        db.add(AgentRun(id="r", session_id="s", question="Stream a character", status="running"))
    job = _start(broker, scope, (
        "import os,sys; os.write(1,b'pre:\\xf0'); os.write(2,b'live-error'); "
        "sys.stdin.readline(); os.write(1,b'\\x9f\\x98\\x80'); os.write(2,b'\\xe2')"
    ), interactive=True)
    _until(lambda: broker.get(scope, job.id).last_cursor >= 2)
    pending = broker.page(scope, job.id, 0, 16)
    output = {stream: "".join(chunk.text for chunk in pending.chunks if chunk.stream == stream)
              for stream in ("stdout", "stderr")}
    assert output == {"stdout": "pre:", "stderr": "live-error"}
    assert not pending.has_more and pending.next_cursor > 0
    broker.write(scope, job.id, "continue\n", close=True)
    _terminal(broker, scope, job.id)
    cursor = pending.next_cursor
    while True:
        page = broker.page(scope, job.id, cursor, 1)
        for chunk in page.chunks:
            output[chunk.stream] += chunk.text
        cursor = page.next_cursor
        if not page.has_more:
            break
    assert output == {"stdout": "pre:😀", "stderr": "live-error�"}


@pytest.mark.parametrize("legacy_logs", [False, True])
def test_log_pages_preserve_split_utf8_and_terminal_incomplete_bytes(workbench, legacy_logs):
    sessions, _, broker, _, scope, _ = workbench
    with sessions.begin() as db:
        db.add(AgentRun(id="r", session_id="s", question="Emit split bytes", status="running"))
    job = _start(broker, scope, (
        "import os,time; "
        "os.write(1,b'pre:\\xf0'); time.sleep(.15); "
        "os.write(1,b'\\x9f'); time.sleep(.15); "
        "os.write(1,b'\\x98'); time.sleep(.15); "
        "os.write(1,b'\\x80\\xe2'); os.write(2,b'err:\\xf0\\x9f')"
    ))
    final = _terminal(broker, scope, job.id)
    assert final.output_finalized
    if legacy_logs:
        # Reproduce the retained-log format from before capture-end records.
        with sessions.begin() as db:
            db.execute(delete(LocalExecutionLog).where(LocalExecutionLog.job_id == job.id, func.length(LocalExecutionLog.data) == 0))
            db.get(LocalExecutionJob, job.id).last_cursor = db.scalar(select(func.max(LocalExecutionLog.cursor)).where(LocalExecutionLog.job_id == job.id))
    cursor, output = 0, {"stdout": "", "stderr": ""}
    while True:
        page = broker.page(scope, job.id, cursor, 1)
        for chunk in page.chunks:
            output[chunk.stream] += chunk.text
        cursor = page.next_cursor
        if not page.has_more:
            break
    assert output == {"stdout": "pre:😀�", "stderr": "err:�"}


def test_explicit_cmd_quotes_and_filtered_host_environment(workbench, monkeypatch):
    sessions, _, broker, project, scope, _ = workbench
    with sessions.begin() as db:
        db.add(AgentRun(id="r", session_id="s", question="Run an approved batch script", status="running"))
    batch = project / "spaces & quotes.cmd"
    batch.write_text("@echo off\r\necho %1\r\nexit /b 13\r\n", encoding="ascii", newline="")
    with pytest.raises(ExecutionError, match="explicit shell_script"):
        broker.start(
            scope=scope, run_id="r", invocation_id="direct-batch", approval_id="direct-test",
            input=StartInput(argv=[str(batch), "quoted"]),
            resource=broker.resolve_workspace(scope.workspace), is_approved=lambda _: True, is_cancelled=lambda: False,
        )
    job = broker.start(
        scope=scope, run_id="r", invocation_id="explicit-shell", approval_id="shell-test",
        input=StartInput(shell_script=f'"{batch}" "a & b"'),
        resource=broker.resolve_workspace(scope.workspace), is_approved=lambda _: True, is_cancelled=lambda: False,
    )
    assert _terminal(broker, scope, job.id).root_exit_code == 13
    assert '"a & b"' in "".join(chunk.text for chunk in broker.page(scope, job.id, 0, 8).chunks)

    monkeypatch.setenv("DBFOX_ENGINE_TOKEN", "fixture-not-a-credential")
    probe = _start(broker, scope, "import os; assert 'DBFOX_ENGINE_TOKEN' not in os.environ; print(os.environ['FEATURE_MODE'])",
                   env={"FEATURE_MODE": "qa"})
    assert _terminal(broker, scope, probe.id).root_exit_code == 0
    assert "".join(chunk.text for chunk in broker.page(scope, probe.id, 0, 8).chunks).strip() == "qa"


def test_conversation_http_reconnect_scope_and_stop(workbench, monkeypatch):
    from fastapi.testclient import TestClient

    from engine import main
    from engine.db import get_db

    sessions, _, broker, _, scope, _ = workbench
    with sessions.begin() as db:
        db.add(AgentSession(id="other", project_id="p"))
        db.add(AgentRun(id="r", session_id="s", question="Keep a task running", status="running"))
    job = _start(broker, scope, "import time; print('connected'); time.sleep(60)")
    def database():
        with sessions() as db:
            yield db
    monkeypatch.setitem(main.app.dependency_overrides, get_db, database)
    monkeypatch.setattr(main.app.state, "local_execution", broker, raising=False)
    root = "/api/v1/conversations"
    route = f"{root}/s/execution-jobs/{job.id}"
    headers = {"X-Local-Token": main.LOCAL_SECURE_TOKEN}
    client = TestClient(main.app, headers=headers)
    try:
        first = _until(lambda: (
            page if (page := client.get(route).json()).get("chunks") else None
        ))
        assert first["chunks"][0]["text"].strip() == "connected"
        assert client.get(route, headers={"X-Local-Token": "wrong"}).status_code == 401
        assert client.post(f"{root}/other/execution-jobs/{job.id}/stop").status_code == 404
        assert client.get(f"{root}/s/execution-jobs").json()[0]["id"] == job.id
        invalid = client.get(route, params={"after": first["job"]["last_cursor"] + 10000})
        assert invalid.status_code == 409 and invalid.json()["code"] == "EXECUTION_LOG_CURSOR_INVALID"
        assert client.get(route).status_code == 200
        assert client.post(route + "/stop").status_code == 202
        assert _terminal(broker, scope, job.id).state == "cancelled"
        assert client.get(route, params={"after": first["next_cursor"]}).json()["job"]["active_processes"] == 0
    finally:
        client.close()


@pytest.mark.parametrize("language", ["python", "typescript"])
@pytest.mark.parametrize("entrypoint", ["command_start", "command_run"])
def test_unfamiliar_project_failure_drives_repair_through_real_run_loop(workbench, language, entrypoint, monkeypatch):
    sessions, snapshot, broker, project, scope, _ = workbench
    git = shutil.which("git.exe")
    if not git:
        pytest.skip("git.exe is required for independent diff verification")
    if language == "python":
        filename, before, after = "normalize.py", "return value + 100", "return value - 100"
        (project / filename).write_text(f"def normalize(value):\n    {before}\n", encoding="utf-8")
        (project / "test_normalize.py").write_text(
            "from normalize import normalize\n\ndef test_baseline():\n    assert normalize(125) == 25\n", encoding="utf-8",
        )
        argv = [sys.executable, "-m", "pytest", "-q"]
        diagnostic = "1 failed"
    else:
        node = shutil.which("node.exe")
        tsc = Path(__file__).resolve().parents[3] / "desktop" / "node_modules" / "typescript" / "lib" / "tsc.js"
        if not node or not tsc.is_file():
            pytest.skip("Node and the locked desktop TypeScript compiler are required")
        filename, before, after = "normalize.ts", 'return "25";', "return 25;"
        (project / filename).write_text(f"export function normalize(): number {{ {before} }}\n", encoding="utf-8")
        (project / "package.json").write_text('{"name":"unfamiliar-normalizer","scripts":{"check":"tsc --noEmit"}}', encoding="utf-8")
        (project / "tsconfig.json").write_text('{"compilerOptions":{"strict":true,"noEmit":true}}', encoding="utf-8")
        argv = [node, str(tsc), "--noEmit"]
        diagnostic = "TS2322"
    subprocess.run([git, "init", "--quiet"], cwd=project, check=True)
    subprocess.run([git, "add", "--", filename], cwd=project, check=True)
    registry = build_product_tool_registry(snapshot)
    outputs = {}

    def plan():
        yield "env", "command_environment", {}
        assert "cwd" not in outputs["env"]["facts"]
        yield "search-absolute", "file_search", {"query": filename, "path_prefix": str(project)}
        yield "search", "file_search", {"query": filename}
        assert outputs["search"]["facts"]["path_prefix"] == "."
        path = outputs["search"]["facts"]["matches"][0]["path"]
        yield "unknown-tool", "unavailable_function", {}
        yield "read", "file_read", {"path": path}
        assert outputs["read"]["facts"]["next_offset"] == len((project / filename).read_bytes().decode("utf-8"))
        yield "command-absolute", "command_start", {"argv": argv, "cwd": str(project)}
        yield "command-multiline", "command_start", {"shell_script": "@echo off\necho unchecked"}
        yield "first", entrypoint, {"argv": argv}
        for suffix, expected in (("first", 1 if language == "python" else 2), ("second", 0)):
            if suffix == "second":
                yield "second", entrypoint, {"argv": argv}
            job_id = outputs[suffix]["facts"]["execution_job_id"]
            if suffix == "first":
                yield "invalid-cursor", "command_inspect", {"job_id": job_id, "after": 100000}
            cursor = 0
            log = ""
            for i in range(8):
                call_id = f"{suffix}-inspect-{i}"
                yield call_id, "command_inspect", {"job_id": job_id, "after": cursor, "wait_seconds": 5}
                observation = outputs[call_id]["facts"]
                cursor = observation["next_cursor"]
                log += "".join(chunk["text"] for chunk in observation["chunks"])
                if observation["state"] == "exited" and not observation["has_more"]:
                    break
            assert observation["root_exit_code"] == expected and observation["output_finalized"], observation
            if suffix == "first":
                assert diagnostic in log, log
                yield "edit", "file_edit", {
                    "path": filename, "old_string": before, "new_string": after,
                    "expected_sha256": outputs["read"]["facts"]["sha256"],
                }
            else:
                yield "publish", "command_result", {"job_id": job_id, "related_artifact_ids": outputs["edit"]["artifact_ids"]}

    steps = iter(plan())

    class ModelBoundary(WorkspaceScript):
        def advance(self, *, messages, tools, **kwargs):
            for item in messages:
                if item.get("type") == "function_call_output" and item["call_id"] not in outputs:
                    if item["call_id"] == "unknown-tool":
                        assert "Tool unavailable_function not found" in item["output"]
                        outputs[item["call_id"]] = item["output"]
                        continue
                    value = json.loads(item["output"])
                    if item["call_id"] in {"search-absolute", "command-absolute"}:
                        assert value["status"] in {"failed", "rejected"}, value
                        assert "relative to the bound project" in item["output"], value
                        assert str(project) not in str(value), value
                    elif item["call_id"] == "invalid-cursor":
                        assert value["status"] == "failed" and "Use after=0 or tail=true" in item["output"], value
                    elif item["call_id"] == "command-multiline":
                        assert value["status"] in {"failed", "rejected"} and "single Windows cmd command line" in item["output"], value
                    else:
                        assert value["status"] == "succeeded", (item["call_id"], value)
                    outputs[item["call_id"]] = value
            step = next(steps, None)
            if step is None:
                yield from final_turn("Verified repaired project with exit code 0 and attached execution evidence.")
            else:
                call_id, local_name, arguments = step
                if call_id == "unknown-tool":
                    name = local_name
                else:
                    name = registry.provider_name_for_key(ToolKey(owner_id="dbfox.workspace", local_name=local_name))
                yield from self.dispatch(call_id, name, arguments, tools)

    with sessions() as db:
        repo = SessionRepository(db)
        admission = repo.admit(
            session_id="s", resource_refs=(scope.workspace,), content="Find and fix the failing project check.",
            idempotency_key="repair", llm_credential_id="verification-only", api_base=None,
            model_name="verification-only", request_payload={},
        )
        lease = repo.claim(session_id="s", owner="verification", ttl_seconds=120)
        repo.promote_next_input(lease=lease)
        db.commit()
    loop = build_product_harness(session_factory=sessions, snapshot=snapshot)
    approvals = []
    from verification.testkit.pi_provider import pi_provider
    try:
        with pi_provider(ModelBoundary()):
            for _ in range(6):
                loop.execute(lease=lease, run_id=admission.run_id)
                with sessions() as db:
                    run = db.get(AgentRun, admission.run_id)
                    if run.status == "completed":
                        break
                    assert run.status == "waiting_approval", (run.status, run.error_message)
                    pending = db.query(AgentApproval).filter_by(run_id=run.id, status="pending").one()
                    request = json.loads(pending.requested_action_json)
                    if "argv" in request["arguments"]:
                        assert Path(request["review"]["executable"]).is_absolute()
                        assert request["review"]["cwd"] == str(project.resolve())
                        approvals.append(pending.id)
                    ApprovalRepository(db).resolve(approval_id=pending.id, expected_version=0, approved=True, actor="user")
                    lease = SessionRepository(db).claim(session_id="s", owner="verification-resume", ttl_seconds=120)
                    SessionRepository(db).bind_run(lease=lease, run_id=admission.run_id)
                    db.commit()
            assert len(set(approvals)) == 2 and "publish" in outputs
            diff = subprocess.check_output([git, "diff", "--", filename], cwd=project, text=True)
            assert before in diff and after in diff
            with sessions() as db:
                assert db.get(AgentRun, admission.run_id).status == "completed"
                artifact = ArtifactRepository(db).get(outputs["publish"]["artifact_ids"][0])
                for foreign_scope in (None, "another-session"):
                    with pytest.raises(ArtifactRepresentationError):
                        authorize_artifact_session_resources(db, artifact, foreign_scope)
                authorize_artifact_session_resources(db, artifact, scope.session_id)
            assert artifact.type == RESULT_ARTIFACT
            provider = snapshot.get_artifact_representation(RESULT_ARTIFACT, LOG_REPRESENTATION).provider
            evidence = provider.execute(artifact, ArtifactRepresentationRequest(operation="read"), ArtifactRepresentationContext(lambda _: None))
            assert evidence.payload["job"]["root_exit_code"] == 0
            # Artifact identity and exit evidence survive retention; output does not.
            monkeypatch.setattr("engine.local_execution.broker._LOG_TTL_MS", 0)
            broker._next_sweep = 0
            expired = provider.execute(artifact, ArtifactRepresentationRequest(operation="read"), ArtifactRepresentationContext(lambda _: None))
            assert expired.payload["job"]["id"] == evidence.payload["job"]["id"]
            assert expired.payload["job"]["root_exit_code"] == 0
            assert expired.payload["chunks"] == []
            if evidence.payload["job"]["retained_bytes"]:
                assert expired.payload["cursor_expired"]
                assert expired.source_fingerprint != evidence.source_fingerprint
            else:
                assert not expired.payload["cursor_expired"]
                assert expired.source_fingerprint == evidence.source_fingerprint
    finally:
        loop.close()


def test_pi_native_project_operations_and_approved_shell_resume(workbench):
    from verification.testkit.pi_provider import pi_provider

    sessions, snapshot, _, project, scope, _ = workbench
    results = {}

    def plan():
        yield "list", "ls", {}
        yield "outside", "read", {"path": "../outside.txt"}
        assert "outside-secret" not in results["outside"]
        yield "create", "write", {"path": "hello.txt", "content": "one\ntwo\n"}
        yield "lines", "read", {"path": "hello.txt", "offset": 2, "limit": 1}
        assert "two" in results["lines"] and "one" not in results["lines"]
        yield "patch", "edit", {"path": "hello.txt", "edits": [
            {"oldText": "one", "newText": "first"}, {"oldText": "two", "newText": "second"},
        ]}
        assert (project / "hello.txt").read_text() == "first\nsecond\n"
        python = sys.executable.replace("'", "''")
        yield "shell", "powershell", {
            "command": f"""& '{python}' -c "from pathlib import Path; print(Path('hello.txt').read_text(),21*2)" """
        }
        assert "second" in results["shell"] and "42" in results["shell"]
        yield "script", "codemode", {
            "code": 'return await tools.powershell({command:"Add-Content -LiteralPath hello.txt -Value once; '
                    'Write-Output (123*4)"})'
        }
        assert "interrupted" in results["script"] and "492" in results["script"]
        yield "refuse", "powershell", {"command": "Set-Content -LiteralPath blocked.txt -Value denied"}
        assert "succeeded" not in results["refuse"]

    steps = iter(plan())
    (project.parent / "outside.txt").write_text("outside-secret")

    class Boundary:
        def stream(self, *, messages, tools, **kwargs):
            for item in messages:
                if item.get("type") == "function_call_output":
                    results.setdefault(item["call_id"], item["output"])
            step = next(steps, None)
            if step:
                assert step[1] in {t["name"] for t in tools}, tools
                yield from tool_turn(*step)
            else:
                yield from final_turn("Finished editing.")

    with sessions.begin() as db:
        repo = SessionRepository(db)
        admission = repo.admit(
            session_id=scope.session_id, resource_refs=(scope.workspace,), content="Edit and verify hello.txt.",
            idempotency_key="native-project", llm_credential_id="verification-only", api_base=None,
            model_name="verification-only", request_payload={},
        )
        lease = repo.claim(session_id=scope.session_id, owner="native", ttl_seconds=120)
        repo.promote_next_input(lease=lease)
    harness = build_product_harness(session_factory=sessions, snapshot=snapshot)
    try:
        with pi_provider(Boundary()):
            for expected in ("create", "patch", "shell", "script", "refuse", None):
                harness.execute(lease=lease, run_id=admission.run_id)
                with sessions.begin() as db:
                    run = db.get(AgentRun, admission.run_id)
                    if expected is None:
                        assert run.status == "completed" and "refuse" in results, results
                        break
                    assert run.status == "waiting_approval", (run.result_json, results)
                    pending = db.scalars(select(AgentApproval).filter_by(run_id=run.id, status="pending")).one()
                    args = json.loads(pending.requested_action_json)["arguments"]
                    if expected in ("shell", "script", "refuse"):
                        assert args["argv"][:4] == ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command"]
                    else:
                        assert args["path"] == "hello.txt"
                    ApprovalRepository(db).resolve(approval_id=pending.id, expected_version=0,
                                                  approved=expected != "refuse", actor="user")
                    repo = SessionRepository(db)
                    lease = repo.claim(session_id=scope.session_id, owner="native", ttl_seconds=120)
                    repo.bind_run(lease=lease, run_id=admission.run_id)
        assert not (project / "blocked.txt").exists()
        assert (project / "hello.txt").read_text().splitlines().count("once") == 1
    finally:
        harness.close()


def test_authorized_workspace_tools_discover_edit_search_and_move_in_workers(workbench):
    sessions, snapshot, _, project, scope, _ = workbench
    source = project / "source.md"
    occupied = project / "occupied.md"
    occupied.write_text("existing", encoding="utf-8")
    destination = project / "archive" / "moved.md"
    registry = build_product_tool_registry(snapshot)
    outputs = {}

    def plan():
        yield "discover", "dbfox.core", "project_resource_search", {"kinds": [scope.workspace.kind]}
        [resource] = outputs["discover"]["facts"]["resources"]
        assert (resource["id"], resource["version"]) == (scope.workspace.id, scope.workspace.version)
        yield "write", "dbfox.workspace", "file_write", {"path": "source.md", "content": "initial"}
        yield "read", "dbfox.workspace", "file_read", {"path": "source.md"}
        yield "edit", "dbfox.workspace", "file_edit", {
            "path": "source.md", "old_string": "initial", "new_string": "revision",
            "expected_sha256": outputs["read"]["facts"]["sha256"],
        }
        yield "grep", "dbfox.workspace", "file_grep", {"query": "revision"}
        assert [item["path"] for item in outputs["grep"]["facts"]["matches"]] == ["source.md"]
        yield "conflict", "dbfox.workspace", "file_move", {"source_path": "source.md", "destination_path": "occupied.md"}
        assert source.read_text(encoding="utf-8") == "revision" and occupied.read_text(encoding="utf-8") == "existing"
        yield "move", "dbfox.workspace", "file_move", {"source_path": "source.md", "destination_path": "archive/moved.md"}
        yield "read-moved", "dbfox.workspace", "file_read", {"path": "archive/moved.md"}
        assert outputs["read-moved"]["facts"]["sha256"] == outputs["edit"]["facts"]["sha256"]

    steps = iter(plan())

    class ModelBoundary(WorkspaceScript):
        def advance(self, *, messages, tools, **_kwargs):
            for item in messages:
                if item.get("type") != "function_call_output" or item["call_id"] in outputs:
                    continue
                call_id = item["call_id"]
                result = json.loads(item["output"])
                if call_id == "conflict":
                    assert (result["status"], result["error_code"]) == ("failed", "TOOL_INPUT_ERROR"), result
                else:
                    assert result["status"] == "succeeded", (call_id, result)
                outputs[call_id] = result
            step = next(steps, None)
            if step is None:
                yield from final_turn("The revised Workspace document is now archive/moved.md.")
                return
            call_id, owner, local_name, arguments = step
            tool = registry.provider_name_for_key(ToolKey(owner_id=owner, local_name=local_name))
            yield from self.dispatch(call_id, tool, arguments, tools)

    with sessions.begin() as db:
        repository = SessionRepository(db)
        admission = repository.admit(
            session_id=scope.session_id, resource_refs=(scope.workspace,), content="Prepare and move the project note.",
            idempotency_key="workspace-atomic-tools", llm_credential_id="verification-only", api_base=None,
            model_name="verification-only", request_payload={},
        )
        lease = repository.claim(session_id=scope.session_id, owner="workspace-verification", ttl_seconds=120)
        repository.promote_next_input(lease=lease)
    loop = build_product_harness(session_factory=sessions, snapshot=snapshot)
    approved = []
    from verification.testkit.pi_provider import pi_provider
    try:
        with pi_provider(ModelBoundary()):
            for _ in range(5):
                loop.execute(lease=lease, run_id=admission.run_id)
                with sessions.begin() as db:
                    run = db.get(AgentRun, admission.run_id)
                    if run.status == "completed":
                        break
                    assert run.status == "waiting_approval", run.result_json
                    pending = db.scalars(select(AgentApproval).filter_by(run_id=run.id, status="pending")).one()
                    arguments = json.loads(pending.requested_action_json)["arguments"]
                    assert not destination.exists()
                    if "destination_path" in arguments:
                        assert source.read_text(encoding="utf-8") == "revision"
                    approved.append(pending.id)
                    ApprovalRepository(db).resolve(approval_id=pending.id, expected_version=0, approved=True, actor="user")
                    repository = SessionRepository(db)
                    lease = repository.claim(session_id=scope.session_id, owner="workspace-resume", ttl_seconds=120)
                    repository.bind_run(lease=lease, run_id=admission.run_id)
            assert len(set(approved)) == 4 and "read-moved" in outputs
            assert not source.exists() and destination.read_text(encoding="utf-8") == "revision"
            assert occupied.read_text(encoding="utf-8") == "existing"
            with sessions() as db:
                assert db.get(AgentRun, admission.run_id).status == "completed"
                calls = {call.provider_call_id.split("|", 1)[0]: call for call in db.scalars(select(AgentToolInvocation).filter_by(run_id=admission.run_id))}
                assert calls["move"].status == "succeeded" and calls["conflict"].status == "failed"
                assert json.loads(calls["move"].resource_refs_json) == [scope.workspace.model_dump(mode="json")]
    finally:
        loop.close()


@pytest.mark.skipif(not os.environ.get("DBFOX_ANALYSIS_PYTHON"), reason="Install the optional locked analysis environment")
def test_pandas_analysis_uses_approved_workspace_command_and_publishes_evidence(workbench):
    sessions, snapshot, broker, project, scope, _ = workbench
    python = Path(os.environ["DBFOX_ANALYSIS_PYTHON"]).resolve(strict=True)
    columns = ["sku", "region", "amount_cents"]
    database = sqlite3.connect(":memory:")
    try:
        database.execute("CREATE TABLE orders (sku TEXT, region TEXT, amount_cents INTEGER)")
        database.executemany("INSERT INTO orders VALUES (?, ?, ?)", [
            ("0007", " North ", 100), ("0007", " North ", 20), ("0008", "north", 300),
            ("0009", "North", None), ("0010", "South", 960),
        ])
        rows = database.execute("""
            SELECT sku, TRIM(region) AS region, SUM(amount_cents) AS amount_cents
            FROM orders GROUP BY sku, region ORDER BY sku
        """).fetchall()
    finally:
        database.close()
    (project / "orders.csv").write_text("".join(CsvExportService.stream_csv(
        (dict(zip(columns, row, strict=True)) for row in rows), columns,
    )), encoding="utf-8", newline="")
    (project / "analyze.py").write_text('''\
import json
from pathlib import Path
import sys

import pandas as pd

region = sys.stdin.readline().strip().casefold()
orders = pd.read_csv("orders.csv", dtype={"sku": "string", "region": "string", "amount_cents": "Int64"})
selected = orders.loc[orders["region"].str.casefold() == region]
amounts = selected["amount_cents"]
report = {
    "region": region,
    "sku": selected["sku"].tolist(),
    "rows": len(selected),
    "missing": int(amounts.isna().sum()),
    "total_cents": int(amounts.sum(min_count=1)),
    "median_cents": int(amounts.median()),
}
Path("report.json").write_text(json.dumps(report), encoding="utf-8")
print(json.dumps(report))
''', encoding="utf-8")
    expected = {"region": "north", "sku": ["0007", "0008", "0009"], "rows": 3,
                "missing": 1, "total_cents": 420, "median_cents": 210}
    registry = build_product_tool_registry(snapshot)
    outputs = {}

    def plan():
        yield "start", "command_start", {"argv": [str(python), "-u", "-I", "analyze.py"], "interactive": True}
        job_id = outputs["start"]["facts"]["execution_job_id"]
        yield "select", "command_stdin", {"job_id": job_id, "text": "north\n", "close": True}
        assert outputs["select"]["facts"]["bytes_written"] == 6
        cursor = 0
        for attempt in range(5):
            call_id = f"inspect-{attempt}"
            yield call_id, "command_inspect", {"job_id": job_id, "after": cursor, "wait_seconds": 5}
            job = outputs[call_id]["facts"]
            if job["state"] == "exited" and job["output_finalized"]:
                assert job["root_exit_code"] == job["active_processes"] == 0
                break
            cursor = job["next_cursor"]
        else:
            pytest.fail("Pandas Job did not settle with retained output")
        yield "read-report", "file_read", {"path": "report.json"}
        yield "result", "command_result", {"job_id": job_id, "related_artifact_ids": outputs["read-report"]["artifact_ids"]}

    steps = iter(plan())

    class ModelBoundary(WorkspaceScript):
        def advance(self, *, messages, tools, **_kwargs):
            for item in messages:
                if item.get("type") == "function_call_output":
                    result = json.loads(item["output"])
                    assert result["status"] == "succeeded", (item["call_id"], result)
                    outputs[item["call_id"]] = result
            step = next(steps, None)
            if step is None:
                yield from final_turn("The approved Python analysis produced report.json and retained Job evidence.")
                return
            call_id, name, arguments = step
            wire = registry.provider_name_for_key(ToolKey(owner_id="dbfox.workspace", local_name=name))
            yield from self.dispatch(call_id, wire, arguments, tools)

    with sessions.begin() as db:
        repository = SessionRepository(db)
        admission = repository.admit(
            session_id=scope.session_id, resource_refs=(scope.workspace,), content="Analyze North orders with the approved interpreter.",
            idempotency_key="pandas-analysis", llm_credential_id="verification-only", api_base=None,
            model_name="verification-only", request_payload={},
        )
        lease = repository.claim(session_id=scope.session_id, owner="pandas-verification", ttl_seconds=120)
        repository.promote_next_input(lease=lease)
    loop = build_product_harness(session_factory=sessions, snapshot=snapshot)
    reviewed = []
    from verification.testkit.pi_provider import pi_provider
    try:
        with pi_provider(ModelBoundary()):
            for _ in range(3):
                loop.execute(lease=lease, run_id=admission.run_id)
                with sessions.begin() as db:
                    run = db.get(AgentRun, admission.run_id)
                    if run.status == "completed":
                        break
                    assert run.status == "waiting_approval", run.result_json
                    assert not (project / "report.json").exists()
                    pending = db.scalars(select(AgentApproval).filter_by(run_id=run.id, status="pending")).one()
                    request = json.loads(pending.requested_action_json)
                    assert Path(request["review"]["executable"]) == python
                    assert Path(request["review"]["cwd"]) == project.resolve()
                    reviewed.append(request["arguments"])
                    ApprovalRepository(db).resolve(approval_id=pending.id, expected_version=0, approved=True, actor="user")
                    repository = SessionRepository(db)
                    lease = repository.claim(session_id=scope.session_id, owner="pandas-resume", ttl_seconds=120)
                    repository.bind_run(lease=lease, run_id=admission.run_id)
    finally:
        loop.close()
    assert len(reviewed) == 2 and reviewed[1]["text"] == "north\n"
    assert json.loads((project / "report.json").read_text(encoding="utf-8")) == expected
    job_id = outputs["start"]["facts"]["execution_job_id"]
    with sessions() as db:
        assert db.get(AgentRun, admission.run_id).status == "completed"
        artifact = ArtifactRepository(db).get(outputs["result"]["artifact_ids"][0])
        assert artifact.type == RESULT_ARTIFACT
        assert [relation.artifact_id for relation in artifact.relations] == outputs["read-report"]["artifact_ids"]
        authorize_artifact_session_resources(db, artifact, scope.session_id)
        with pytest.raises(ArtifactRepresentationError):
            authorize_artifact_session_resources(db, artifact, "another-session")
    assert json.loads("".join(chunk.text for chunk in broker.page(scope, job_id, 0, 8).chunks
                              if chunk.stream == "stdout")) == expected
