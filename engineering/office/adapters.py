"""DBFox Sidecar HTTP and official Feishu SDK adapters."""
from __future__ import annotations

import json
from urllib.parse import urlparse

import httpx

from .bridge import key_for, safe_id
from .cards import WorkResult


class SidecarAgent:
    def __init__(
        self, origin: str, token: str, *, llm_credential_id: str | None = None,
        model_name: str | None = None, api_base: str | None = None, transport=None,
    ) -> None:
        url = urlparse(origin)
        if (url.scheme != "http" or url.hostname not in {"127.0.0.1", "::1"} or
            url.username or url.password or url.path not in {"", "/"} or
            url.query or url.fragment or not token):
            raise ValueError("DBFox office requires a token and a loopback HTTP origin")
        self.llm_preferences = {
            key: value for key, value in {
                "llm_credential_id": llm_credential_id, "model_name": model_name, "api_base": api_base,
            }.items() if value
        }
        if any(not isinstance(value, str) for value in self.llm_preferences.values()):
            raise ValueError("invalid operator-owned LLM preferences")
        self.client = httpx.Client(
            base_url=origin, headers={"X-Local-Token": token},
            trust_env=False, follow_redirects=False, transport=transport, timeout=8,
        )

    @staticmethod
    def _session(session: str) -> str:
        if not safe_id(session):
            raise ValueError("invalid DBFox session ID")
        return f"/api/v1/conversations/{session}"

    def submit(self, session: str, text: str, key: str) -> str:
        return self._submit(session, text, key, ())

    def submit_followup(self, session: str, text: str, key: str, result: WorkResult) -> str:
        return self._submit(session, text, key, result.artifacts)

    def _submit(self, session: str, text: str, key: str, artifacts: tuple[str, ...]) -> str:
        response = self.client.post(f"{self._session(session)}/inputs",
                                    json={"content": text, "idempotency_key": key,
                                          "references": [{"label": "源分析成果", "artifact_id": a}
                                                         for a in artifacts[:12]],
                                          **self.llm_preferences})
        response.raise_for_status()
        receipt = response.json()
        run = receipt["run_id"]
        if not safe_id(run) or receipt["session_id"] != session:
            raise ValueError("invalid DBFox admission receipt")
        return run

    def outcome(self, session: str, run: str) -> tuple[str, str]:
        result = self.result(session, run)
        return result.state, result.answer

    def result(self, session: str, run: str) -> WorkResult:
        response = self.client.get(self._session(session), params={"run_limit": 100, "item_limit": 1000})
        if response.status_code == 404:
            return WorkResult("missing")
        response.raise_for_status()
        snapshot = response.json()
        state = next((r["status"] for r in snapshot["runs"] if r["id"] == run), "missing")
        if state != "completed":
            return WorkResult(state)
        matches = [
            item for item in snapshot["items"]
            if item["run_id"] == run and item["type"] == "message"
            and item["status"] == "completed"
            and item["payload"].get("role") == "assistant"
            and item["payload"].get("phase") == "final_answer"
        ]
        final = max(matches, key=lambda i: i["sequence"], default=None)
        if not final:
            return WorkResult("missing")
        payload = final["payload"]
        refs = payload.get("artifact_refs", [])
        evidence = payload.get("evidence", [])
        ids = tuple(dict.fromkeys(
            ref["artifact_id"] for ref in [*refs, *evidence]
            if isinstance(ref, dict) and safe_id(ref.get("artifact_id"))
        ))
        versions: list[tuple[str, int]] = []
        if ids:
            if not safe_id(run):
                raise ValueError("invalid DBFox run ID")
            response = self.client.get(f"{self._session(session)}/runs/{run}/artifacts")
            if response.status_code == 404:
                return WorkResult("missing")
            response.raise_for_status()
            authorized = {
                a["id"]: a["version"] for a in response.json()
                if a.get("session_id") == session and a.get("run_id") == run
                and a.get("status") == "completed" and a.get("visibility") in {"primary", "supporting"}
            }
            versions = [(ref, authorized[ref]) for ref in ids if ref in authorized]
        ids = tuple(ref for ref, _ in versions)
        evidence_count = sum(isinstance(e, dict) and e.get("artifact_id") in ids for e in evidence)
        revision = key_for(run, final.get("id"), final.get("revision"), payload.get("content", ""), versions)
        return WorkResult(state, str(payload.get("content", "")), revision, ids, evidence_count)


class FeishuDelivery:
    def __init__(self, client) -> None:
        self.client = client

    def send(self, chat: str, reply_to: str | None, text: str, key: str) -> None:
        self._deliver(chat, reply_to, {"text": text}, key, "text")

    def send_card(self, chat: str, reply_to: str | None, body: dict, key: str) -> str:
        return self._deliver(chat, reply_to, body, key, "interactive")

    def _deliver(self, chat: str, reply_to: str | None, data: dict, key: str, kind: str) -> str:
        from lark_oapi.api.im.v1 import (
            CreateMessageRequest, CreateMessageRequestBody,
            ReplyMessageRequest, ReplyMessageRequestBody,
        )

        content = json.dumps(data, ensure_ascii=False)
        if reply_to:
            body = ReplyMessageRequestBody.builder().msg_type(kind).content(content).uuid(key).build()
            request = ReplyMessageRequest.builder().message_id(reply_to).request_body(body).build()
            response = self.client.im.v1.message.reply(request)
        else:
            body = (CreateMessageRequestBody.builder().receive_id(chat).msg_type(kind)
                    .content(content).uuid(key).build())
            request = (CreateMessageRequest.builder().receive_id_type("chat_id")
                       .request_body(body).build())
            response = self.client.im.v1.message.create(request)
        if not response.success():
            raise RuntimeError("Feishu did not confirm message delivery")
        message_id = getattr(response.data, "message_id", None)
        if not safe_id(message_id):
            raise RuntimeError("Feishu did not return a valid message ID")
        return message_id
