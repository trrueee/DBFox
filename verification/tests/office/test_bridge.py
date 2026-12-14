from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import httpx

from engineering.office.adapters import SidecarAgent
from engineering.office.bridge import Binding, Bridge


class BridgeTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "office.db"
        self.binding = Binding("tenant", "ou_authorized", "oc_private", "session")
        self.now = 1000
        self.requests = []
        self.attempts = []
        self.runs = {}
        self.state = "completed"
        self.reject_delivery = False
        self.agent = SidecarAgent("http://127.0.0.1:18625", "local-secret",
                                  transport=httpx.MockTransport(self.sidecar))
        self.addCleanup(self.agent.client.close)

    def sidecar(self, request):
        self.assertEqual(request.headers["X-Local-Token"], "local-secret")
        suffix = "/inputs" if request.method == "POST" else ""
        self.assertEqual(request.url.path, f"/api/v1/conversations/session{suffix}")
        if request.method == "POST":
            incoming = json.loads(request.content)
            self.requests.append(incoming)
            run = self.runs.setdefault(incoming["idempotency_key"], f"run_{len(self.runs)}")
            return httpx.Response(202, json={"run_id": run, "session_id": "session"})
        return httpx.Response(200, json={
            "runs": [{"id": r, "status": self.state} for r in self.runs.values()],
            "items": [
                {"run_id": r, "type": "message", "status": "completed", "sequence": n,
                 "payload": {"role": "assistant", "phase": phase, "content": text}}
                for r in self.runs.values()
                for n, phase, text in [(1, "commentary", "internal progress"),
                                       (2, "final_answer", f"result for {r}")]
            ],
        })

    def send(self, chat, reply_to, text, key):
        self.attempts.append((chat, reply_to, text, key))
        if self.reject_delivery:
            raise OSError("connection closed after send")

    def open(self, bindings=None):
        bridge = Bridge(self.db, [self.binding] if bindings is None else bindings,
                        self.agent, self, clock=lambda: self.now)
        self.addCleanup(bridge.db.close)
        return bridge

    def event(self, message="om_1", kind="p2p", person="ou_authorized", tenant="tenant"):
        return {
            "header": {"tenant_key": tenant, "event_type": "im.message.receive_v1"},
            "event": {
                "sender": {"sender_type": "user", "sender_id": {"open_id": person}},
                "message": {"chat_type": kind, "message_type": "text", "chat_id": "oc_private",
                            "message_id": message, "content": json.dumps({"text": "按渠道核对退款"})},
            },
        }

    def test_conversation_roundtrip_restart_and_dedup(self):
        first = self.open()
        self.assertFalse(first.ingest(self.event(kind="group")))
        self.assertFalse(first.ingest(self.event(person="ou_other")))
        self.assertFalse(first.ingest(self.event(tenant="other")))
        self.assertTrue(first.ingest(self.event()))
        self.assertFalse(first.ingest(self.event()))
        first.tick()
        self.now += 2
        second = self.open()
        second.tick()
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.attempts[0][:3], ("oc_private", "om_1", "result for run_0"))
        self.assertEqual(second.db.execute("SELECT state,body FROM inbox").fetchone()[:], ("sent", ""))
        self.assertTrue(second.ingest(self.event("om_2")))
        second.tick()
        self.now += 2
        second.tick()
        self.assertEqual(self.attempts[-1][:3], ("oc_private", "om_2", "result for run_1"))

    def test_retry_send_idempotency_and_revocation(self):
        bridge = self.open()
        bridge.ingest(self.event())
        bridge.tick()
        self.now += 2
        self.reject_delivery = True
        bridge.tick()
        self.now += 2
        self.reject_delivery = False
        bridge.tick()
        self.assertEqual(self.attempts[0], self.attempts[1])
        bridge.ingest(self.event("om_revoked"))
        self.open([]).tick()
        self.assertEqual(len(self.requests), 1)

    def test_schedule_coalesces_and_waiting_approval_stays_local(self):
        bridge = self.open()
        bridge.schedule("hourly", self.binding, "营业日报", 100, 60)
        self.state = "waiting_approval"
        bridge.tick()
        self.now += 2
        bridge.tick()
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.attempts, [])
        self.state = "completed"
        self.now += 10
        bridge.tick()
        self.assertEqual(self.attempts[0][:3], ("oc_private", None, "result for run_0"))


if __name__ == "__main__":
    unittest.main()
