"""Only CLI/transport and the model boundary are scripted."""

import io
import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import select

from engine import continuing, feishu, feishu_cli as cli
from engine.api import feishu as api
from engine.models import AgentRun, AgentMessage, ContinuingTask, FeishuExchange, FeishuLink
from verification.tests.system.test_continuing_work import setup_task


@pytest.fixture
def office(db_session, monkeypatch):
    snapshot = SimpleNamespace(resource_providers=(), session_resource_contributions=())
    scheduler, task, due = setup_task(db_session, snapshot)
    service = feishu.Office(scheduler.factory, scheduler.coordinator, snapshot)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(office=service)))
    monkeypatch.setattr(cli, "identity", lambda *a: ("cli_test", "ou_me"))
    monkeypatch.setattr(cli, "verified_identity", lambda *a: ("cli_test", "ou_me"))
    body = api.OfficeProfile(profile="dbfox", session="s")
    preview = api.inspect(body, request)
    grant = api.OfficeGrant(
        **body.model_dump(),
        fingerprint=preview.fingerprint,
        incoming=True,
        replies=True,
        document="doc123",
        tasks={task: db_session.get(ContinuingTask, task).revision}
    )
    assert api.connect(grant, request)
    link = api.links(request)[0]
    assert not link.listening and link.peer == "ou_me"
    return service, scheduler, task, due, link.id, request


def message(text="review", **extra):
    return dict(
        {
            "type": cli.MESSAGE,
            "message_id": "om_1",
            "sender_id": "ou_me",
            "sender_type": "user",
            "message_type": "text",
            "chat_type": "p2p",
            "chat_id": "oc_me",
            "content": text,
            "create_time": str(int(time.time() * 1000) + 1),
        },
        **extra
    )


def test_private_only_replay_status_and_revocation(office, monkeypatch):
    svc, _, _, _, key, request = office

    def receive(event):
        with svc.factory.begin() as db:
            return feishu.receive(db, key, cli.MESSAGE, event, svc.snapshot)

    for invalid in (
        dict(chat_type="group"),
        dict(sender_id="ou_someone"),
        dict(sender_type="bot"),
        dict(create_time="123"),
        dict(message_type="image"),
    ):
        assert receive(message(**invalid)) is None
    send = Mock()
    monkeypatch.setattr(cli, "send", send)
    assert not receive(message("/status", message_id="om_status"))
    svc.deliver(key)
    assert send.call_count == 1 and "空闲" in send.call_args.args[-1]
    assert receive(message()) == "s"
    assert not receive(message(event_id="new-delivery"))
    with svc.factory() as db:
        runs = list(db.scalars(select(AgentRun)))
        assert len(runs) == 2
        run = next(r for r in runs if r.status == "queued")
        run_id = run.id
        assert feishu.for_run(db, run, svc.snapshot)["peer"] == "ou_me"
    assert api.links(request)[0].last_run == run_id
    api.disconnect(key, request)
    assert not receive(message(message_id="om_after"))
    with svc.factory() as db:
        assert not db.get(FeishuLink, key)
        run = db.get(AgentRun, run_id)
        assert run.cancel_requested
        with pytest.raises(ValueError):
            feishu.for_run(db, run, svc.snapshot)


def test_comment_scope_and_ambiguous_delivery(office, monkeypatch):
    svc, _, _, _, key, request = office
    event = dict(
        type=cli.COMMENT,
        app_id="cli_test",
        file_token="doc123",
        event_id="evt1",
        from_open_id="ou_me",
        timestamp=str(int(time.time() * 1000) + 1),
    )
    with svc.factory.begin() as db:
        assert not feishu.receive(db, key, cli.COMMENT, dict(event, file_token="wrong"), svc.snapshot)
        assert feishu.receive(db, key, cli.COMMENT, event, svc.snapshot) == "s"
    with svc.factory.begin() as db:
        assert not feishu.receive(db, key, cli.COMMENT, event, svc.snapshot)
        run = db.scalar(select(AgentRun).where(AgentRun.status == "queued"))
        run.status = "completed"
        db.get(AgentMessage, run.assistant_message_id).content = "new finding"
    send = Mock(side_effect=cli.Unavailable("uncertain"))
    monkeypatch.setattr(cli, "send", send)
    with pytest.raises(cli.Unavailable):
        svc.deliver(key)
    feishu.Office(svc.factory, svc.coordinator, svc.snapshot).deliver(key)
    assert send.call_count == 1 and send.call_args.args[-1] == "new finding"
    assert api.links(request)[0].uncertain


def test_bound_status_and_quiet_handoff(office):
    svc, scheduler, task, due, key, _ = office
    scheduler.tick(task, due)
    with svc.factory.begin() as db:
        run = db.get(AgentRun, db.get(ContinuingTask, task).run_id)
        run.status = "running"
        continuing.manage(db, run.id, dict(action="handoff", note="internal baseline"), svc.snapshot)
        run.status = "completed"
    scheduler.tick(task, due + 1)
    with svc.factory.begin() as db:
        status = continuing.describe(db.get(ContinuingTask, task))
        assert status["handoff"] == "internal baseline" and not status["notice"]
        assert not feishu.receive(db, key, cli.MESSAGE, message("/tasks"), svc.snapshot)
        db.flush()
        reply = db.scalars(select(FeishuExchange)).one().body
        assert task[:8] in reply and "scheduled" in reply and "internal" not in reply


def test_task_notification_uses_existing_settlement(office, monkeypatch):
    svc, scheduler, task, due, key, request = office
    scheduler.tick(task, due)
    with svc.factory.begin() as db:
        run = db.get(AgentRun, db.get(ContinuingTask, task).run_id)
        run.status = "running"
        continuing.manage(db, run.id, dict(action="report", summary="important"), svc.snapshot)
        run.status = "completed"
    scheduler.tick(task, due + 1)
    sender = Mock()
    monkeypatch.setattr(cli, "send", sender)
    svc.deliver(key)
    svc.deliver(key)
    sender.assert_called_once()
    assert sender.call_args.args[-1] == "important"
    assert api.links(request)[0].last_delivery == "sent"
    with svc.factory() as db:
        assert db.scalar(select(FeishuExchange)).body is None


def test_cli_fixed_identity_and_no_command_or_file_injection(monkeypatch):
    for name in ("profile", "as", "output", "file", "jq"):
        with pytest.raises(ValueError):
            cli.arguments("docs +fetch", {name: "other"})
    with pytest.raises(ValueError):
        cli.arguments("docs +fetch", {"doc": "@credentials"})
    args, data = cli.arguments("docs +create", {"content": "@secret", "title": "test"})
    assert data == "@secret" and "@secret" not in args
    assert args[:4] == ["docs", "+create", "--as", "user"]
    monkeypatch.setenv("DBFOX_ENGINE_TOKEN", "test")
    assert "DBFOX_ENGINE_TOKEN" not in cli.options()["env"]
    transport = Mock()
    monkeypatch.setattr(cli, "call", transport)
    monkeypatch.setattr(cli, "confirm", lambda *a: False)
    assert "拒绝" in cli.execute(
        {"app": "app", "peer": "ou_me"},
        dict(command="im +messages-send", flags={"text": "result", "user-id": "ou_other"}),
        "run",
        None,
        None,
        None,
        None,
    )
    transport.assert_not_called()


def test_cli_official_profile_contract(monkeypatch):
    def call(profile, args, **kwargs):
        if args[0] == "auth":
            return {
                "appId": "cli_ok",
                "identities": {"user": {"openId": "ou_me", "verified": True}, "bot": {"verified": False}},
            }
        if args == ["--version"]:
            return "lark-cli version 1.0.101"
        return {
            "appId": "cli_ok",
            "profile": profile,
            "identity": args[-1],
            "brand": "feishu",
            "available": True,
            "onBehalfOf": {"openId": "ou_me"},
        }

    monkeypatch.setattr(cli, "call", call)
    assert cli.identity("dbfox", True) == ("cli_ok", "ou_me")
    assert cli.verified_identity("dbfox") == ("cli_ok", "ou_me")
    with pytest.raises(cli.Unavailable):
        cli.verified_identity("dbfox", True)
    with pytest.raises(cli.Unavailable):
        cli.verify(dict(profile="dbfox", app="cli_other", peer="ou_me"))


def test_official_ndjson_after_consumer_restart(office, monkeypatch):
    from unittest.mock import MagicMock

    service, _, _, _, key, _ = office
    monkeypatch.setattr(cli, "executable", lambda: "lark-cli.exe")
    child = MagicMock()
    child.__enter__.return_value = child
    monkeypatch.setattr(feishu.subprocess, "Popen", Mock(return_value=child))
    with service.factory() as db:
        cfg = feishu.settings(db.get(FeishuLink, key))
    event = message()
    for _ in range(2):
        child.stdout = io.BytesIO((json.dumps(event) + "\n").encode())
        child.stderr = io.BytesIO(b"[event] ready event_key=im.message.receive_v1\n")
        service.listen(cfg, cli.MESSAGE)
    service.coordinator.wake.assert_called_once_with("s")


def test_confirmed_transfer_stages_approved_bytes_and_fences_replay(office, monkeypatch, tmp_path):
    svc, _, _, _, key, _ = office
    with svc.factory.begin() as db:
        link = db.get(FeishuLink, key)
        cfg = feishu.settings(link)
    with svc.factory.begin() as db:
        from engine.agent.repositories.session import SessionRepository

        run_id = (
            SessionRepository(db)
            .admit(
                session_id="s",
                resource_refs=(),
                content="upload",
                idempotency_key="upload",
                llm_credential_id="cred",
                api_base=None,
                model_name="model",
                request_payload={},
            )
            .run_id
        )
        db.get(AgentRun, run_id).status = "running"
    path = tmp_path / "data.csv"
    path.write_bytes(b"before")

    def approve(*args):
        path.write_bytes(b"after")
        return True

    def transport(profile, args, cwd, body):
        assert "user" in args and (Path(cwd) / "transfer.csv").read_bytes() == b"before"
        return {"ok": True}

    def claim(signature, completed):
        with svc.factory.begin() as db:
            feishu.record_write(db, svc.snapshot, cfg, run_id, signature, completed)

    monkeypatch.setattr(cli, "confirm", approve)
    monkeypatch.setattr(cli, "call", Mock(side_effect=transport))
    request = dict(command="drive +upload", flags={"folder-token": "abc"}, path="data.csv")
    cli.execute(cfg, request, run_id, Mock(), lambda: None, lambda _: path, claim)
    path.write_bytes(b"before")
    with pytest.raises(cli.Unavailable):
        cli.execute(cfg, request, run_id, Mock(), lambda: None, lambda _: path, claim)
    assert cli.call.call_count == 1
