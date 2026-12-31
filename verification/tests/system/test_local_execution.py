"""Windows processes and real Tool Runtime; only the model boundary is scripted."""

from __future__ import annotations

import json
import sys
import time

import pytest
from sqlalchemy.orm import sessionmaker

from engine.agent.artifact import artifact_payload_contracts
from engine.agent.repositories.session import SessionRepository
from engine.dlc.api import DlcOperationContext
from engine.local_execution.history import supported
from engine.local_execution.contracts import ExecutionScope
from engine.local_execution.records import LocalExecutionJob, LocalExecutionLog
from engine.models import AgentRun, AgentSession, Project
from engine.runtime_composition import (
    active_runtime_snapshot,
    build_product_harness,
    compose_local_execution,
    initialize_runtime_snapshot,
    set_active_runtime_snapshot,
)
from verification.support.metadata import create_migrated_metadata_engine
from verification.tests.integration.stream_fixtures import final_turn, tool_turn
from verification.tests.system.test_system_dlc_bootstrap import _workspace_bundle

pytestmark = pytest.mark.skipif(not supported(), reason="PowerShell execution targets Windows 11 x64")


@pytest.fixture
def workbench(tmp_path, monkeypatch, request):
    previous = active_runtime_snapshot()
    registry = artifact_payload_contracts
    saved_contracts, saved_frozen = registry._contracts, registry._frozen
    registry._contracts = {key: value for key, value in saved_contracts.items() if not key[0].startswith("dbfox.workspace.")}
    registry._frozen = False
    runtime = tmp_path / "runtime"
    monkeypatch.setenv("DBFOX_RUNTIME_DIR", str(runtime))
    product = getattr(request, "param", None) == "product"
    if product:
        monkeypatch.setenv("DBFOX_PRODUCT_RUNTIME", "1")
    else:
        package_dir, manifest_path = _workspace_bundle(tmp_path)
        monkeypatch.setenv("DBFOX_SYSTEM_DLC_DIR", str(package_dir))
        monkeypatch.setenv("DBFOX_SYSTEM_DLC_MANIFEST", str(manifest_path))
    engine = create_migrated_metadata_engine(tmp_path / "metadata.sqlite")
    sessions = sessionmaker(bind=engine)
    history = None
    try:
        base = initialize_runtime_snapshot(runtime / "dlcs")
        if not product:
            assert base.active_dlcs[0].system_pinned
        snapshot, history = compose_local_execution(base, sessions)
        assert history is not None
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
            ref, = (item.to_scope_ref() for provider in snapshot.resource_providers for item in provider(db, "p")
                    if item.kind == "dbfox.workspace.root")
        yield sessions, snapshot, history, project, ExecutionScope("s", ref), binding
    finally:
        engine.dispose()
        registry._contracts, registry._frozen = saved_contracts, saved_frozen
        set_active_runtime_snapshot(previous)


def test_pi_native_project_operations_and_live_confirmation(workbench, monkeypatch):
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
            "command": f"""Set-Content -LiteralPath sample.py -Value 'print("月结")'
& '{python}' -c "from pathlib import Path; print(Path('hello.txt').read_text(),21*2,'月结')" """
        }
        assert (project / "sample.py").read_text(encoding="utf-8-sig").strip() == 'print("月结")'
        assert "月结" in results["shell"]
        assert "second" in results["shell"] and "42" in results["shell"]
        yield "script", "codemode", {
            "code": 'return await tools.powershell({command:"Add-Content -LiteralPath hello.txt -Value once; '
                    'Write-Output (123*4)"})'
        }
        assert "492" in results["script"]
        yield "refuse", "powershell", {"command": "Set-Content -LiteralPath blocked.txt -Value denied"}
        assert "succeeded" not in results["refuse"]

    steps = iter(plan())
    (project / "月结政策.md").write_text("private-policy-body")
    (project / "sample.py").write_bytes(b"private-program-body")
    (project / "report.md").write_bytes(b"private-report-body")
    from hashlib import sha256
    (project / "review.dbfox.json").write_text(json.dumps({
        "format": "dbfox.files.v1", "inputs": {"sample.py": sha256(b"private-program-body").hexdigest()},
        "outputs": {"report.md": sha256(b"private-report-body").hexdigest()}}))
    (project / ".env").write_text("sensitive")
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
        with pi_provider(Boundary()) as requests:
            prompts = []

            def confirm(run_id, host, event):
                assert run_id == admission.run_id
                prompts.append(event["message"])
                return "blocked.txt" not in event["message"]

            monkeypatch.setattr("engine.pi_host.bridge.confirm", confirm)
            harness.execute(lease=lease, run_id=admission.run_id)
            with sessions.begin() as db:
                run = db.get(AgentRun, admission.run_id)
                assert run.status == "completed" and "refuse" in results, results
            initial = json.dumps(requests[0]["input"], ensure_ascii=False)
            assert "月结政策.md" in initial and "project_root_snapshot" in initial
            assert "review.dbfox.json" in initial and "program_changed" not in initial
            assert "private-program-body" not in initial and "private-report-body" not in initial
            assert "program_changed" in json.dumps(requests[-1]["input"])
            assert "private-policy-body" not in initial and '".env"' not in initial
            assert len(prompts) == 5
            assert "Add-Content" in prompts[3]
        assert not (project / "blocked.txt").exists()
        assert (project / "hello.txt").read_text().splitlines().count("once") == 1
    finally:
        harness.close()

@pytest.mark.parametrize("workbench", ["product"], indirect=True)
def test_pi_reads_project_tables_without_persisting_samples(workbench):
    from decimal import Decimal
    from openpyxl import Workbook
    import pyarrow as pa
    import pyarrow.parquet as pq

    from engine.models import AgentTurn
    from verification.testkit.pi_provider import pi_provider

    sessions, snapshot, _, project, scope, _ = workbench
    book = Workbook()
    book.active.title = "备货"
    book.active.append(["品名", "email"])
    book.active.append(["仅本轮可见", "secret-email"])
    book.create_sheet("运价").append(["元", 32])
    hidden = book.create_sheet("hidden")
    hidden.append(["hidden-value"])
    hidden.sheet_state = "hidden"
    book.save(project / "计划.xlsx")
    book.close()
    data = pa.table({"serial": [2**60, 7], "price": [Decimal("3.14"), None],
                     "token": ["sensitive-value", "sensitive-value"]})
    pq.write_table(data, project / "入库.parquet")
    with pa.ipc.new_stream(str(project / "账单.arrow"), data.schema) as writer:
        writer.write_table(data)
    (project / "broken.xlsx").write_bytes(b"PK-invalid-archive")
    (project / "test.db").write_bytes(b"SQLite format 3\x00private")
    (project / "名单.CSV").write_bytes(
        '编号,备注,email\r\n001,"第一行\r\n第二行",mail-secret\r\n003,忽略,secret\r\n'.encode("utf-8-sig"))
    (project / "签收.tsv").write_text("code\tdesc\n03\t到货\n", encoding="utf8")
    calls = iter([{"path": "计划.xlsx"}, {"path": "入库.parquet", "limit": 1},
                  {"path": "账单.arrow", "offset": 2}, {"path": "broken.xlsx"}, {"path": "test.db"},
                  {"path": "名单.CSV", "offset": 2, "limit": 1}, {"path": "签收.tsv"}])

    class Boundary:
        def stream(self, **kwargs):
            params = next(calls, None)
            if params:
                yield from tool_turn(params["path"].split(".")[-1] + str(len(requests)), "read", params)
            else:
                yield from final_turn("Reviewed.")

    with sessions.begin() as db:
        repo = SessionRepository(db)
        rid = repo.admit(session_id="s", resource_refs=(scope.workspace,), content="Review tables",
                         idempotency_key="binary", llm_credential_id="verification-only", api_base=None,
                         model_name="verification-only", request_payload={}).run_id
        lease = repo.claim(session_id="s", owner="native", ttl_seconds=120)
        repo.promote_next_input(lease=lease)
    harness = build_product_harness(session_factory=sessions, snapshot=snapshot)
    try:
        with pi_provider(Boundary()) as requests:
            harness.execute(lease=lease, run_id=rid)
        outputs = [m["output"] for m in requests[-1]["input"] if m.get("type") == "function_call_output"]
        assert len(outputs) == 7, outputs
        book, parquet, arrow, broken, database, csv, tsv = outputs
        assert "仅本轮可见" in book and "运价" in book and "[REDACTED]" in book, book
        assert "secret-email" not in book and "hidden-value" not in book
        assert str(2**60) in parquet and "3.14" in parquet and "sensitive-value" not in parquet, parquet
        assert str(2**60) not in arrow and "7" == json.loads(arrow)["facts"]["preview"]["rows"][0][0]
        assert "PK-invalid" not in broken and "private" not in database and "Binary database" in database
        sample = json.loads(csv)["facts"]["preview"]
        assert sample["more"] and sample["rows"] == [["001", "第一行\r\n第二行", "[REDACTED]"]]
        assert json.loads(tsv)["facts"]["preview"]["rows"][-1] == ["03", "到货"]
        with sessions() as db:
            assert db.get(AgentRun, rid).status == "completed"
            entries = "".join(t.pi_entries_json or "" for t in db.query(AgentTurn).filter_by(run_id=rid))
            assert "visible_sheets" in entries and "仅本轮可见" not in entries and str(2**60) not in entries
            assert "第二行" not in entries and "到货" not in entries
    finally:
        harness.close()


def test_pi_explicit_branch_restores_settled_tools_after_provider_failure(workbench):
    import httpx
    from verification.testkit.pi_chat_smoke import events
    from verification.testkit.pi_provider import pi_provider

    sessions, snapshot, _, project, scope, _ = workbench
    (project / "evidence.txt").write_text("verified-total-910")
    harness = build_product_harness(session_factory=sessions, snapshot=snapshot)

    class Boundary:
        def respond(self, request):
            step = len(requests)
            if step == 2:
                return httpx.Response(400, json={"error": {"message": "private-error-body"}})
            stream = (events(step, "read", {"path": "evidence.txt"}, False) if step == 1 else
                      events(step, None, {}, False, text="Reviewed."))
            return httpx.Response(200, content="".join(f"data: {json.dumps(e)}\n\n" for e in stream))

    def ask(key, **options):
        with sessions.begin() as db:
            repo = SessionRepository(db)
            rid = repo.admit(
                session_id="s", resource_refs=(scope.workspace,), content=key, idempotency_key=key,
                llm_credential_id="verification-only", api_base=None, model_name="verification-only",
                request_payload=options,
            ).run_id
            lease = repo.claim(session_id="s", owner="pi", ttl_seconds=120)
            repo.promote_next_input(lease=lease)
        harness.execute(lease=lease, run_id=rid)
        with sessions.begin() as db:
            run = db.get(AgentRun, rid)
            if key == "investigate":
                assert run.status == "failed" and json.loads(run.result_json)["pi_checkpoint"]
                assert run.error_code == "MODEL_PROVIDER_REQUEST_REJECTED"
                assert "private-error-body" not in str(run.error_message)
            else:
                assert run.status == "completed"
            SessionRepository(db).release(lease=lease)
        return rid

    try:
        with pi_provider(Boundary()) as requests:
            failed = ask("investigate")
            (project / "evidence.txt").write_text("changed")
            ask("unrelated")
            assert "verified-total-910" not in json.dumps(requests[-1]["input"])
            ask("continue", branch_from_run_id=failed)
            ask("follow-up")
            assert len(requests) == 5
            for payload in requests[-2:]:
                history = json.dumps(payload["input"])
                assert history.count("verified-total-910") == 1
                assert "unrelated" not in history and "private-error-body" not in history
    finally:
        harness.close()


@pytest.mark.parametrize("summary,notify,notice", [
    ("found an arrival", "important", "found an arrival"),
    (None, "important", None),
    (None, "always", "工作已完成"),
])
def test_pi_scheduled_wake_restores_session_without_project_commands(workbench, summary, notify, notice):
    from unittest.mock import Mock
    from engine.continuing import Scheduler
    from engine.models import ContinuingTask
    from verification.testkit.pi_provider import pi_provider

    sessions, snapshot, _, project, scope, _ = workbench
    service = Scheduler(sessions, Mock(), snapshot)
    harness = build_product_harness(session_factory=sessions, snapshot=snapshot)
    steps = iter([
        ("conflict", {"action": "propose", "plan": {
            "goal": "review arrivals", "folder": "", "repeat": "once", "delay_minutes": 1,
        }}),
        ("proposal", {"action": "propose", "plan": {
            "goal": "review arrivals", "folder": "", "repeat": "daily", "notify": notify, "delay_minutes": 1,
        }}),
        None,
        ("missing-path", {"action": "read"}),
        ("notice", {"action": "finish", **({"summary": summary} if summary else {})}),
        None,
    ])

    class Boundary:
        def stream(self, *, messages, tools):
            step = next(steps)
            if step:
                yield from tool_turn(step[0], "continuing_work", step[1])
            else:
                yield from final_turn("Recorded.")

    def execute(run_id):
        with sessions.begin() as db:
            repo = SessionRepository(db)
            lease = repo.claim(session_id="s", owner="pi", ttl_seconds=120)
            repo.promote_next_input(lease=lease)
        harness.execute(lease=lease, run_id=run_id)
        with sessions.begin() as db:
            assert db.get(AgentRun, run_id).status == "completed"
            SessionRepository(db).release(lease=lease)

    try:
        with pi_provider(Boundary()) as requests:
            with sessions.begin() as db:
                first = SessionRepository(db).admit(
                    session_id="s", resource_refs=(scope.workspace,), content="Watch arrivals",
                    idempotency_key="watch", llm_credential_id="fixture", api_base=None,
                    model_name="scripted", request_payload={},
                )
            execute(first.run_id)
            with sessions() as db:
                task = db.query(ContinuingTask).one()
                key = task.id
                service.decide(key, task.revision, "start")
            service.tick(key, time.time())
            service.coordinator.wake.assert_not_called()
            (project / "arrival.csv").write_text("arrived")
            service.tick(key, time.time() + 65)
            service.coordinator.wake.assert_called_once_with("s")
            with sessions() as db:
                execute(db.get(ContinuingTask, key).run_id)
            service.tick(key, time.time() + 66)
            with sessions() as db:
                task = db.get(ContinuingTask, key)
                assert task.status == "completed" and task.notice == notice
            assert "Omit folder" in json.dumps(requests[1]["input"])
            inputs = json.dumps(requests[3]["input"], ensure_ascii=False)
            assert "等待时间已过" in inputs
            assert "exact relative path" in json.dumps(requests[4]["input"])
            assert "project_root_snapshot" not in inputs
            assert "Watch arrivals" in inputs and "arrival.csv" in inputs
            names = {t["name"] for t in requests[3]["tools"]}
            assert "continuing_work" in names
            assert names.isdisjoint({"powershell", "bash", "edit", "write", "ls", "find", "grep"})
    finally:
        harness.close()


def test_pi_feishu_private_question_and_resumption(workbench, monkeypatch):
    from unittest.mock import Mock
    from engine import feishu, feishu_cli as cli
    from engine.models import AgentQuestionRequest, FeishuExchange
    from verification.testkit.pi_provider import pi_provider

    sessions, snapshot, _, _, scope, _ = workbench
    harness = build_product_harness(session_factory=sessions, snapshot=snapshot)
    service = feishu.Office(sessions, Mock(), snapshot)
    sent = []
    monkeypatch.setattr(cli, "verify", lambda *a: None)
    monkeypatch.setattr(cli, "send", lambda link, key, text: sent.append(text))
    monkeypatch.setattr(cli, "call", lambda *a, **kw: {"record": "private-target-37"})
    monkeypatch.setattr(cli, "confirm", lambda *a: True)
    steps = iter(["start", "read", "done", "ask", "resume"])

    class Boundary:
        def stream(self, *, messages, tools):
            name = next(steps)
            if name == "ask":
                yield from tool_turn("ask", "request_clarification", {"question":"Which city?", "reason":"scope"})
            elif name == "read":
                yield from tool_turn("doc", "feishu", {"command":"docs +fetch", "flags":{"doc":"doc123"}})
            else:
                yield from final_turn("Answer " + name)

    def execute(run_id, expected="completed", resume=False):
        with sessions.begin() as db:
            repo = SessionRepository(db)
            lease = repo.claim(session_id="s", owner="pi", ttl_seconds=120)
            if resume:
                repo.bind_run(lease=lease, run_id=run_id)
            else:
                repo.promote_next_input(lease=lease)
        harness.execute(lease=lease, run_id=run_id)
        with sessions.begin() as db:
            assert db.get(AgentRun, run_id).status == expected
            if expected == "completed":
                SessionRepository(db).release(lease=lease)

    def local(text):
        with sessions.begin() as db:
            admitted = SessionRepository(db).admit(
                session_id="s", resource_refs=(scope.workspace,), content=text,
                idempotency_key=text, llm_credential_id="fixture", api_base=None,
                model_name="scripted", request_payload={},
            )
        execute(admitted.run_id)

    def receive(mid, text):
        with sessions.begin() as db:
            event = dict(type=cli.MESSAGE, sender_type="user", sender_id="ou_me", chat_type="p2p",
                         chat_id="oc_me", message_type="text", content=text, message_id=mid,
                         create_time=str(int(time.time()*1000)+1))
            assert feishu.receive(db, key, cli.MESSAGE, event, snapshot) == "s"

    try:
        with pi_provider(Boundary()) as requests:
            local("Plan")
            with sessions.begin() as db:
                key = feishu.bind(db, snapshot, "s", "dbfox", "cli_test", "ou_me", True, True, "", []).id
            local("Check office source")
            assert "private-target-37" in json.dumps(requests[2]["input"])
            receive("om_msg", "Apply that plan")
            with sessions() as db:
                run_id = db.query(FeishuExchange).one().run_id
            execute(run_id, "waiting_input")
            names = {tool["name"] for tool in requests[3]["tools"]}
            assert names.isdisjoint({"bash","powershell","edit","write","feishu","continuing_work"})
            assert "private-target-37" not in json.dumps(requests[3]["input"])
            service.deliver(key)
            with sessions() as db:
                question = db.query(AgentQuestionRequest).one()
                assert question.id in sent[0]
                receive("om_answer", "/answer " + question.id + " Shanghai")
            execute(run_id, resume=True)
            service.deliver(key)
            assert "Shanghai" in json.dumps(requests[4]["input"])
            assert "Answer resume" in sent[-1]
    finally:
        harness.close()


def test_execution_history_preserves_utf8_and_revokes_access(workbench):
    sessions, _, history, _, scope, binding = workbench
    now = time.time_ns() // 1_000_000
    command = dict(executable="python.exe", argv=["python.exe"], shell_script=None, cwd=".",
                   lifetime="foreground", interactive=False, timeout_seconds=30)
    parts = [b"start:\xf0", b"\x9f", b"\x98", b"\x80"]
    with sessions.begin() as db:
        db.add(LocalExecutionJob(
            id="archived", invocation_id="inv", approval_id="decision", run_id="old", session_id="s",
            workspace_id=scope.workspace.id, workspace_generation=scope.workspace.version,
            engine_generation="previous", state="exited", command_json=json.dumps(command),
            stdin_open=False, output_finalized=True, first_cursor=1, last_cursor=4,
            retained_bytes=10, total_bytes=10, created_at=now, finished_at=now,
        ))
        db.flush()
        for cursor, data in enumerate(parts, 1):
            db.add(LocalExecutionLog(job_id="archived", cursor=cursor, stream="stdout",
                                     byte_end=6+cursor, data=data))
    assert history.page(scope, "archived", 3, 1).chunks[0].text == "😀"
    binding("delete")
    with pytest.raises(ValueError):
        history.page(scope, "archived", 0, 1)
