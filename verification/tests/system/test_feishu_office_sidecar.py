"""Real FastAPI admission/projection, offline provider and no external traffic."""

import httpx
import pytest

from engine.agent.repositories.session import SessionRepository
from engine.api import conversation_commands
from engine.main import LOCAL_SECURE_TOKEN
from engineering.office.adapters import SidecarAgent


class NoModelCoordinator:
    def wake(self, _session_id):
        pass


def test_office_admits_private_message_once_via_product_route(client, db_session, monkeypatch):
    session_id = SessionRepository(db_session).create(project_id=None, title="Feishu synthetic").id
    db_session.commit()
    monkeypatch.setattr(conversation_commands, "coordinator", lambda _: NoModelCoordinator())
    monkeypatch.setattr(client.app.state, "local_model", None, raising=False)

    def loopback(request):
        response = client.request(
            request.method, request.url.raw_path.decode(), content=request.content,
            headers=dict(request.headers),
        )
        return httpx.Response(response.status_code, headers=response.headers, content=response.content)

    adapter = SidecarAgent(
        "http://127.0.0.1:18625", LOCAL_SECURE_TOKEN,
        llm_credential_id="fixture-vault-reference", model_name="fixture-model",
        transport=httpx.MockTransport(loopback),
    )
    with adapter.client:
        a = adapter.submit(str(session_id), "核对本周退款", "feishu:test-once")
        assert adapter.submit(str(session_id), "核对本周退款", "feishu:test-once") == a
        assert adapter.outcome(str(session_id), a) == ("queued", "")
        projection = client.get(f"/api/v1/conversations/{session_id}").json()
        assert len(projection["runs"]) == 1


@pytest.mark.parametrize("ingress", ["button", "direct-reply", "invalidated-source"])
def test_result_card_followup_uses_real_dbfox_loopback_and_source_artifact(
    client, db_session, monkeypatch, tmp_path, ingress,
):
    import json
    import socket
    from threading import Thread
    from time import monotonic, sleep

    import uvicorn

    from engine.agent.artifact import ArtifactType
    from engine.agent.repositories.artifact import ArtifactRepository
    from engine.agent.repositories.run import RunRepository
    from engine.agent.response import AnswerCandidate, ComposedResponse, CompletionDisposition
    from engineering.office.bridge import Binding, Bridge

    repo = SessionRepository(db_session)
    session = str(repo.create(project_id=None, title="Authorized private collab").id)
    db_session.commit()
    monkeypatch.setattr(conversation_commands, "coordinator", lambda _: NoModelCoordinator())
    monkeypatch.setattr(client.app.state, "local_model", None, raising=False)
    endpoint = socket.socket()
    endpoint.bind(("127.0.0.1", 0))
    port = endpoint.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(client.app, lifespan="off", log_level="error"))
    thread = Thread(target=server.run, kwargs={"sockets": [endpoint]}, daemon=True)
    thread.start()

    class Vendor:
        messages = []

        def send_card(self, chat, reply, body, key):
            self.messages.append((chat, reply, body, key))
            return "om_card"

    vendor = Vendor()
    scope = Binding("tenant", "ou_person", "oc_private", session)
    now = [1000.0]
    state_path = tmp_path / "office-card.db"
    bridge = None
    try:
        deadline = monotonic() + 10
        while not server.started and monotonic() < deadline:
            sleep(0.01)
        assert server.started
        agent = SidecarAgent(
            f"http://127.0.0.1:{port}", LOCAL_SECURE_TOKEN,
            llm_credential_id="fixture-vault-reference", model_name="fixture-model",
        )
        with agent.client:
            bridge = Bridge(state_path, [scope], agent, vendor, clock=lambda: now[0], result_cards=True)
            assert bridge.ingest({
                "header": {"event_type": "im.message.receive_v1", "tenant_key": "tenant"},
                "event": {
                    "sender": {"sender_type": "user", "sender_id": {"open_id": "ou_person"}},
                    "message": {"message_type": "text", "chat_type": "p2p", "chat_id": "oc_private",
                                "message_id": "om_source", "content": '{"text":"请核对退款"}'},
                },
            })
            bridge.tick()
            run_id = bridge.db.execute("SELECT run FROM inbox").fetchone()["run"]
            assert run_id
            lease = repo.claim(session_id=session, owner="fixture")
            assert lease is not None
            repo.promote_next_input(lease=lease)
            artifact = ArtifactRepository(db_session).create(
                lease=lease, run_id=run_id, turn_id=None, artifact_type=ArtifactType.MARKDOWN,
                title="分析底稿", payload={"content": "PRIVATE_ARTIFACT_BODY"},
            )
            RunRepository(db_session).complete(lease=lease, response=ComposedResponse(
                session_id=session, run_id=run_id, completion_disposition=CompletionDisposition.COMPLETE,
                answer=AnswerCandidate(text="退款金额合计 120 元。"), artifacts=[artifact],
                referenced_artifact_ids=[artifact.id],
            ))
            db_session.commit()
            now[0] += 2
            bridge.tick()
            chat, reply, body, _ = vendor.messages[0]
            assert (chat, reply) == ("oc_private", "om_source")
            assert body["schema"] == "2.0"
            wire = json.dumps(body, ensure_ascii=False)
            assert "退款金额合计 120 元。" in wire and "PRIVATE_ARTIFACT_BODY" not in wire
            assert artifact.id not in wire and LOCAL_SECURE_TOKEN not in wire
            payload = body["body"]["elements"][2]["behaviors"][0]["value"]

            def action(user="ou_person", card="om_card"):
                return {
                    "header": {"event_type": "card.action.trigger", "tenant_key": "tenant"},
                    "event": {"operator": {"open_id": user, "tenant_key": "tenant"},
                              "context": {"open_chat_id": "oc_private", "open_message_id": card},
                              "action": {"tag": "button", "value": payload}},
                }

            assert not bridge.ingest_card_action(action(user="ou_other"))
            assert not bridge.ingest_card_action(action(card="om_foreign"))
            now[0] += 1800
            assert not bridge.ingest_card_action(action())
            now[0] -= 1799
            def direct_reply(parent):
                return {
                    "header": {"event_type": "im.message.receive_v1", "tenant_key": "tenant"},
                    "event": {"sender": {"sender_type": "user", "sender_id": {"open_id": "ou_person"}},
                              "message": {"message_type": "text", "chat_type": "p2p",
                                          "chat_id": "oc_private", "message_id": "om_command",
                                          "parent_id": parent, "content": '{"text":"/dbfox evidence"}'}},
                }

            assert not bridge.ingest(direct_reply("om_foreign"))
            if ingress == "direct-reply":
                assert bridge.ingest(direct_reply("om_card"))
            else:
                assert bridge.ingest_card_action(action())
            assert not bridge.ingest_card_action(action())
            assert not bridge.ingest(direct_reply("om_card"))
            if ingress == "invalidated-source":
                from engine.models import AgentArtifactRecord

                db_session.get(AgentArtifactRecord, artifact.id).status = "stale"
                db_session.commit()
            bridge.db.close()
            bridge = Bridge(state_path, [scope], agent, vendor, clock=lambda: now[0], result_cards=True)
            bridge.tick()
            projection = agent.client.get(f"/api/v1/conversations/{session}").raise_for_status().json()
            if ingress == "invalidated-source":
                assert len(projection["runs"]) == 1
                assert bridge.db.execute("SELECT state FROM inbox WHERE state='stale'").fetchone()
                return
            assert len(projection["runs"]) == 2
            newest = next(r for r in projection["runs"] if r["id"] != run_id)
            user = next(i for i in projection["items"] if i["id"] == newest["user_message_id"])
            assert "请复核" in user["payload"]["content"]
            assert user["payload"]["references"][0]["artifact_id"] == artifact.id
    finally:
        if bridge is not None:
            bridge.db.close()
        server.should_exit = True
        thread.join(timeout=10)
        endpoint.close()
