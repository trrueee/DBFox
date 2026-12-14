"""Loopback Responses fixture; never a claim about the intelligence of a real model.

Run in a fresh process: python -m verification.testkit.pi_chat_smoke
"""

from __future__ import annotations

from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from secrets import token_hex
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
from types import SimpleNamespace

from fastapi.testclient import TestClient
from sqlalchemy import select


def events(n: int, name: str, args: dict, progress: bool):
    rid = f"resp_{n}"
    yield {"type": "response.created", "response": {"id": rid, "status": "in_progress"}}
    output = []
    if progress:
        message = {"type": "message", "role": "assistant", "id": f"msg_{n}", "content": []}
        yield {"type": "response.output_item.added", "output_index": 0, "item": message}
        for delta in ("检查", "订单"):
            yield {"type": "response.output_text.delta", "output_index": 0, "content_index": 0, "delta": delta}
        message["content"] = [{"type": "output_text", "text": "检查订单", "annotations": []}]
        message["status"] = "completed"
        yield {"type": "response.output_item.done", "output_index": 0, "item": message}
        output.append(message)
    index = len(output)
    call = {"type": "function_call", "name": name, "call_id": f"call_{n}", "id": f"fc_{n}", "arguments": ""}
    yield {"type": "response.output_item.added", "output_index": index, "item": call}
    call["arguments"] = json.dumps(args)
    yield {"type": "response.function_call_arguments.delta", "output_index": index, "delta": call["arguments"]}
    yield {"type": "response.output_item.done", "output_index": index, "item": call}
    yield {"type": "response.completed", "response": {
        "id": rid, "output": [*output, call], "status": "completed",
        "usage": {"input_tokens": 50, "output_tokens": 10, "total_tokens": 60},
    }}


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        env = self.server
        env.requests.append(body)
        n = len(env.requests)
        assert self.path == "/v1/responses" and body["store"] is False
        assert os.environ["DBFOX_ENGINE_TOKEN"] not in json.dumps(body)
        names = {tool["name"].split("__")[-1]: tool["name"] for tool in body["tools"]}
        expected = {"sql_validate", "sql_execute_readonly", "submit_answer"}
        if env.catalog:
            expected.update({"schema_list", "schema_search", "schema_inspect"})
        assert set(names) == expected, names
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        if env.case == "cancel":
            env.entered.set()
            env.resume.wait(10)
            return
        if env.case == "disconnect":
            return
        responses = [json.loads(i["output"]) for i in body["input"] if i.get("type") == "function_call_output"]
        if env.catalog:
            name, args = catalog_call(env, names, responses)
        elif not responses:
            name = names["sql_validate"]
            args = {"database_id": env.database_id if env.case != "wrong_db" else "not_admitted",
                    "sql": "SELECT SUM(total_cents) AS total FROM orders"}
            if env.case == "write":
                args["sql"] = "DELETE FROM orders"
        elif len(responses) == 1 and env.case != "write":
            name = names["sql_execute_readonly"]
            args = {"database_id": env.database_id,
                    "validation_artifact_id": responses[0]["facts"]["validation_artifact_id"]}
        else:
            name = "submit_answer"
            source = "artifact_fake"
            if env.case == "success" and len(responses) == 2:
                facts = responses[1]["facts"]
                assert "6000" in json.dumps(facts["rows"])
                source = facts["artifact_id"]
                env.result_id = source
            args = {"parts": [{"text": "总计 6000 分。", "citations": [source]}]}
        for item in events(n, name, args, progress=not responses):
            self.wfile.write(("data: " + json.dumps(item) + "\n\n").encode())
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")


def catalog_call(env, names, results):
    # Scripted protocol fixture. The question and first prompt do not include the
    # randomized table or column. Never equate this with autonomous schema linking.
    if not results:
        return names["schema_list"], {"database_id": (
            "not_admitted" if env.case == "catalog_wrong_db" else env.database_id
        )}
    tables = results[0]["facts"]["tables"]
    if env.case == "catalog_only":
        return "submit_answer", {"parts": [{"text": "尚未查询。", "citations": []}]}
    if len(results) == 1:
        return names["schema_search"], {"queries": ["net_cents"]}
    matches = results[1]["facts"]["candidates"]
    assert matches and matches[0]["table_name"] in [item["table_name"] for item in tables]
    table, column = matches[0]["table_name"], matches[0]["column_name"]
    if len(results) == 2:
        return names["schema_inspect"], {"targets": [table]}
    details = results[2]["facts"]["inspections"][0]["details"]
    assert details["name"] == table and column in [item["name"] for item in details["columns"]]
    assert table.isidentifier() and column.isidentifier()
    if len(results) == 3:
        return names["sql_validate"], {"sql": f'SELECT SUM("{column}") AS total FROM "{table}"'}
    if len(results) == 4:
        return names["sql_execute_readonly"], {
            "validation_artifact_id": results[3]["facts"]["validation_artifact_id"],
        }
    assert len(results) == 5 and "8100" in json.dumps(results[4]["facts"]["rows"])
    env.result_id = results[4]["facts"]["artifact_id"]
    return "submit_answer", {"parts": [{"text": "净额 8100 分。", "citations": [env.result_id]}]}


def settled(client: TestClient, url: str, run_id: str) -> dict:
    deadline = monotonic() + 30
    while monotonic() < deadline:
        detail = client.get(url).raise_for_status().json()
        run = next(r for r in detail["runs"] if r["id"] == run_id)
        if run["status"] in {"completed", "failed", "cancelled"}:
            return run
        sleep(0.05)
    raise AssertionError("Run did not settle")


def verify(root: Path, server: ThreadingHTTPServer):
    os.environ.update(DBFOX_RUNTIME_DIR=str(root / "runtime"), DBFOX_PI_CHAT="1", DBFOX_PRODUCT_RUNTIME="1",
                      DBFOX_DATABASE_URL="", DBFOX_ENGINE_TOKEN=token_hex(32))
    if server.catalog:
        os.environ["DBFOX_PI_CHAT"] = "catalog"
    from engine import main
    from engine.agent.loop import LIVE_STREAM_HUB
    from engine.db import SessionLocal
    from engine.models import AgentEvidenceRecord, AgentToolInvocation, AgentTurn, Project
    from engine.pi_host.bridge import PiChatExecutor
    from verification.bench.capabilities.dbfox_data.direct.runtime import _invoke, _seed_database

    class Local:
        configured = True
        profile = SimpleNamespace(model_name="fixture:local", model_digest="a"*64,
                                  context_length=32768, output_token_limit=4096)

        def __init__(self, path):
            pass

        def require_profile(self):
            return self.profile

        def endpoint(self):
            return SimpleNamespace(api_base=f"http://127.0.0.1:{server.server_port}/v1")

        def close(self):
            pass

    main.ManagedLocalModel = Local
    server.requests, server.entered, server.resume = [], Event(), Event()
    headers = {"X-Local-Token": main.LOCAL_SECURE_TOKEN}
    with TestClient(main.app, headers=headers) as client:
        assert isinstance(main.app.state.agent_coordinator.run_loop, PiChatExecutor)
        source = root / "orders.sqlite"
        _seed_database(source)
        if server.catalog:
            table, column = "ledger_" + token_hex(4), "net_cents_" + token_hex(4)
            with sqlite3.connect(source) as connection:
                connection.executescript(
                    f"CREATE TABLE {table} ({column} INTEGER, gross_cents INTEGER);"
                    f"INSERT INTO {table} VALUES (5200,6000),(2900,3000);"
                )
            connection.close()
        digest = sha256(source.read_bytes()).digest()
        with SessionLocal() as db:
            db.add(Project(id="p1", name="Pi smoke"))
            db.commit()
        snapshot = main.get_active_runtime_snapshot()
        profile = _invoke(snapshot, "p1", "profiles.create", {
            "name": "Orders", "provider": "sqlite", "environment": "test", "is_read_only": True,
            "initial_database_name": str(source), "initial_database_display_name": "Orders",
        })
        server.database_id = profile.databases[0].id
        _invoke(snapshot, "p1", "catalog.refresh", {"database_id": server.database_id})
        root_url = "/api/v1/conversations"
        created = client.post(root_url, json={
            "project_id": "p1", "resource_intents": [{"kind": "dbfox.data.database", "id": server.database_id}],
        }).raise_for_status().json()
        sid = created["session"]["id"]
        url = root_url + "/" + sid
        cases = ("success", "success", "wrong_db", "forged", "write", "disconnect", "cancel")
        if server.catalog:
            cases = ("discover", "catalog_only", "catalog_wrong_db")
        for index, case in enumerate(cases):
            server.resume.clear()
            server.case = case
            payload = {
                "content": ("本账期净额有多少分？" if server.catalog else f"问题{index}：orders.total_cents 总计多少？"),
                "idempotency_key": f"question_{index}",
                "answer_requirements": {"evidence": "when_observed"}, "delivery_mode": "queue",
                "workspace_context": {}, "selected_artifact_ids": [],
            }
            before = len(server.requests)
            with LIVE_STREAM_HUB.subscribe_session(sid) as live:
                response = client.post(url + "/inputs", json=payload)
                assert response.status_code == 202, response.text
                run_id = response.json()["run_id"]
                assert client.post(url + "/inputs", json=payload).json()["run_id"] == run_id
                if case == "cancel":
                    assert server.entered.wait(10)
                    cancelled_at = monotonic()
                    client.post(url + "/runs/" + run_id + "/cancel").raise_for_status()
                run = settled(client, url, run_id)
                server.resume.set()
                if case == "cancel":
                    assert monotonic() - cancelled_at < 5, "Cancellation waited for provider timeout"
                requests = server.requests[before:]
                print("case", case, "requests", len(requests), "terminal", run["status"], flush=True)
                with SessionLocal() as db:
                    evidence = list(db.scalars(select(AgentEvidenceRecord).where(AgentEvidenceRecord.run_id == run_id)))
                    turns = list(db.scalars(select(AgentTurn).where(AgentTurn.run_id == run_id)))
                    invocations = list(db.scalars(select(AgentToolInvocation).where(AgentToolInvocation.run_id == run_id)))
                    assert len(requests) == len(turns)
                    assert all("rows" not in turn.context_snapshot_json for turn in turns)
                    if case == "discover":
                        first = json.dumps(requests[0], ensure_ascii=False)
                        assert table not in first and column not in first
                        assert run["status"] == "completed" and len(requests) == len(invocations) == 6
                        assert len(evidence) == 1 and evidence[0].artifact_id == server.result_id
                        assert "8100" in evidence[0].label and "8100" in json.dumps(run["result"])
                        assert all(i.status == "succeeded" for i in invocations)
                    elif case == "success":
                        assert run["status"] == "completed" and len(requests) == len(invocations) == 3, run
                        assert len(evidence) == 1 and evidence[0].artifact_id == server.result_id
                        assert evidence[0].session_id == sid and "6000" in evidence[0].label
                        assert "6000" in json.dumps(run["result"])
                        text = ""
                        while delta := live.receive(0.1):
                            if delta.run_id == run_id:
                                text += delta.content
                        assert text == "检查订单", text
                        if index == 1:
                            first = json.dumps(requests[0]["input"], ensure_ascii=False)
                            assert "问题0" in first and "总计 6000 分" in first
                            assert "function_call_output" not in first
                    else:
                        assert run["status"] == ("cancelled" if case == "cancel" else "failed")
                        assert not evidence
                        if case in {"wrong_db", "disconnect", "cancel", "catalog_wrong_db"}:
                            assert len(requests) == 1 and not invocations
                        if case == "write":
                            assert all(not i.tool_name.endswith("sql_execute_readonly") for i in invocations)
                assert sha256(source.read_bytes()).digest() == digest
        if server.catalog:
            print("PASS: dynamic schema discovery, aggregate, refusal for metadata-only and foreign scope")
        else:
            print("PASS: product HTTP entry, SDK streaming, SQLite, citations, history, no retries, cancellation")


if __name__ == "__main__":
    with TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        server.catalog = "--catalog" in sys.argv
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            verify(Path(tmp), server)
        finally:
            server.shutdown()
