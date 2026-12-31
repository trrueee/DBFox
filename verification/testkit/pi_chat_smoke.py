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


def events(n: int, name: str | None, args: dict, progress: bool, extra=(), *, text="", ids=()):
    rid = f"resp_{n}"
    yield {"type": "response.created", "response": {"id": rid, "status": "in_progress"}}
    output = []
    if progress or text:
        message = {"type": "message", "role": "assistant", "id": f"msg_{n}", "content": []}
        yield {"type": "response.output_item.added", "output_index": 0, "item": message}
        for delta in ((text,) if text else ("检查", "订单")):
            yield {"type": "response.output_text.delta", "output_index": 0, "content_index": 0, "delta": delta}
        message["content"] = [{"type": "output_text", "text": text or "检查订单", "annotations": []}]
        message["status"] = "completed"
        yield {"type": "response.output_item.done", "output_index": 0, "item": message}
        output.append(message)
    for idx, (tool, arguments) in enumerate(((name, args), *extra) if name else ()):
        index = len(output)
        suffix = str(n) if idx == 0 else f"{n}_{idx}"
        call = {"type": "function_call", "name": tool, "call_id": ids[idx] if ids else f"call_{suffix}",
                "id": f"fc_{suffix}", "arguments": ""}
        yield {"type": "response.output_item.added", "output_index": index, "item": call}
        call["arguments"] = json.dumps(arguments)
        yield {"type": "response.function_call_arguments.delta", "output_index": index, "delta": call["arguments"]}
        yield {"type": "response.output_item.done", "output_index": index, "item": call}
        output.append(call)
    yield {"type": "response.completed", "response": {
        "id": rid, "output": output, "status": "completed",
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
        assert expected <= names.keys() and {"read", "codemode", "tool_search"} <= names.keys(), names
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        if env.case == "live_input":
            env.entered.set()
            assert env.resume.wait(30)
            for item in events(n, None, {}, False, text=f"natural-{n}"):
                self.wfile.write(("data: " + json.dumps(item) + "\n\n").encode())
            self.wfile.write(b"data: [DONE]\n\n")
            return
        if env.case == "cancel":
            env.entered.set()
            env.resume.wait(10)
            return
        if env.case == "disconnect":
            return
        searches = {i["call_id"] for i in body["input"] if i.get("type") == "function_call" and i["name"] == "tool_search"}
        responses = [json.loads(i["output"]) for i in body["input"]
                     if i.get("type") == "function_call_output" and i["call_id"] not in searches]
        if getattr(env, "prior", 0) is None:
            env.prior = len(responses)
        responses = responses[getattr(env, "prior", 0):]
        extra = ()
        discover = []
        if env.case.startswith("genui_"):
            discover = ["generated_surface_create"] if env.case == "genui_prior_snapshot" else [
                "dataset_materialize", "result_inspect", "generated_surface_create"]
        elif env.case == "workspace_research":
            discover = ["result_inspect", "result_profile"]
        missing = [key for key in discover if key not in names]
        rejected = [r for r in responses if r.get("status") != "succeeded"]
        draft = ""
        if env.case == "cell_repair" and rejected:
            assert len(responses) == 3 and "Result cell unavailable" in json.dumps(rejected)
            name = "submit_answer"
            rejected = []
            args = {"parts": [{"text": "总计 {{value}} 分。", "citations": [env.result_id],
                               "result_cell": {"row": 1, "column": "total", "value": "6000"}}]}
        elif rejected:
            env.rejections = rejected
            name, args = None, {}
        elif missing:
            assert env.searches < len(discover)
            env.searches += 1
            name, args = "tool_search", {"query": missing[0], "limit": 1}
        elif env.case.startswith("genui_"):
            name, args = genui_call(env, names, responses, body)
        elif env.case in {"workspace_research", "workspace_invalid_batch"}:
            (name, args), *extra = workspace_calls(env, names, responses, body)
        elif env.catalog:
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
            if env.case in {"success", "inline_repair", "inline_unresolved", "cell_repair"} and len(responses) == 2:
                facts = responses[1]["facts"]
                assert "6000" in json.dumps(facts["rows"])
                source = facts["artifact_id"]
                env.result_id = source
            args = {"parts": [{"text": "总计 6000 分。", "citations": [source]}]}
            if env.case == "cell_repair":
                args = {"parts": [{"text": "总计 {{value}} 分。", "citations": [source],
                                   "result_cell": {"row": 1, "column": "total", "value": "6666"}}]}
            if env.case.startswith("inline_"):
                if env.drafted:
                    assert "An Artifact embed does not satisfy" in json.dumps(body["input"])
                if not env.drafted or env.case == "inline_unresolved":
                    name, args = None, {}
                    draft = "总计 6000 分。\n{{artifact:" + source + "}}"
                    env.drafted = True
        for item in events(n, name, args, progress=not responses and not missing, extra=extra,
                           text="未取得可用证据。" if rejected else draft):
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



def workspace_calls(env, names, responses, body):
    facts = [response["facts"] for response in responses]
    if not facts:
        prompt = json.dumps(body["input"], ensure_ascii=False)
        assert 'skill name=' in prompt and '先问清观察窗口' in prompt
        assert '/tmp/dbfox-pi-' not in prompt
        scope = "not_admitted" if env.case == "workspace_invalid_batch" else env.database_id
        return [(names["schema_list"], {"database_id": env.database_id}),
                (names["schema_search"], {"queries": ["net_cents"], "database_id": scope})]
    match = facts[1]["candidates"][0]
    table, column = match["table_name"], match["column_name"]
    assert table.isidentifier() and column.isidentifier()
    if len(facts) == 2:
        return [(names["schema_inspect"], {"targets": [table]})]
    if len(facts) == 3:
        return [(names["sql_validate"], {"sql": f'SELECT SUM("{column}") AS total FROM "{table}"'}),
                (names["sql_validate"], {"sql": f'SELECT COUNT(*) AS n FROM "{table}"'})]
    if len(facts) == 5:
        return [(names["sql_execute_readonly"], {"validation_artifact_id": f["validation_artifact_id"]})
                for f in facts[3:5]]
    if len(facts) == 7:
        assert "8100" in json.dumps(facts[5]["rows"])
        env.result_id = facts[5]["artifact_id"]
        return [(names["result_inspect"], {"result_artifact_id": env.result_id}),
                (names["result_profile"], {"result_artifact_id": facts[6]["artifact_id"]})]
    assert len(facts) == 9 and facts[7]["returned_rows"] == 1 and facts[8]["sample_size"] == 1
    return [("submit_answer", {"parts": [{"text": "净额 8100 分。", "citations": [env.result_id]}]})]

def genui_call(env, names, responses, body):
    facts = [response["facts"] for response in responses]
    if env.case == "genui_prior_snapshot":
        # The fixture has the exact prior ID out of band, not through replay.
        assert not facts
        history = [item for item in body["input"] if item.get("role") == "assistant"]
        context = json.dumps(history, ensure_ascii=False)
        assert env.snapshot_id not in context and env.surface_id not in context
        # This session has no access to the original conversation.
        assert "界面已生成" not in context and "dbfox-ui-v2" not in context, context
        env.prior_attempt_sent = True
        return names["generated_surface_create"], surface_spec(env.snapshot_id)
    if len(facts) == 0:
        return names["sql_validate"], {"sql": "SELECT total_cents FROM orders ORDER BY id"}
    if len(facts) == 1:
        return names["sql_execute_readonly"], {"validation_artifact_id": facts[0]["validation_artifact_id"]}
    if len(facts) == 2:
        return names["dataset_materialize"], {"result_artifact_id": facts[1]["artifact_id"]}
    source = facts[2]["snapshot_artifact_id"]
    if len(facts) == 3:
        return names["result_inspect"], {"result_artifact_id": source}
    if len(facts) == 4 and env.case != "genui_forged_slot":
        assert facts[3]["returned_rows"] == 2
        return names["generated_surface_create"], surface_spec(source)
    slot = 1 if env.case == "genui_forged_slot" else 2
    header = {"surface": "orders", "title": "订单金额", "source": slot, "version": 1, "columns": 2}
    nodes = surface_spec(source)["nodes"]
    fence = chr(96) * 3
    layout = "\n\n" + fence + "dbfox-ui-v2\n" + "\n".join(
        [json.dumps(header, ensure_ascii=False), *(json.dumps({"put": n}, ensure_ascii=False) for n in nodes)]
    ) + "\n" + fence
    if env.case != "genui_forged_slot":
        env.snapshot_id = source
        env.surface_id = facts[4]["surface_artifact_id"]
        layout += "\n\n{{artifact:" + env.surface_id + "}}"
    return "submit_answer", {"parts": [
        {"text": "查询获得两条记录。界面已生成。", "citations": [facts[1]["artifact_id"], source]},
        {"text": layout, "citations": []},
    ]}


def surface_spec(source):
    return {
        "surface": "orders", "title": "订单金额", "source": source, "version": 1, "columns": 2,
        "nodes": [
            {"id": "amount", "type": "select", "title": "筛选金额", "field": "total_cents"},
            {"id": "matches", "type": "count", "title": "行数", "where": "amount"},
            {"id": "rows", "type": "table", "title": "订单明细", "fields": ["total_cents"], "where": "amount"},
            {"id": "distribution", "type": "bars", "title": "金额分布", "field": "total_cents", "where": "amount"},
        ],
    }


def settled(client: TestClient, url: str, run_id: str) -> dict:
    timeout = float(os.environ.get("DBFOX_PI_SMOKE_WAIT_SECONDS", "30"))
    if not 10 <= timeout <= 300:
        raise ValueError("Smoke wait must be 10–300 seconds")
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        detail = client.get(url).raise_for_status().json()
        run = next(r for r in detail["runs"] if r["id"] == run_id)
        if run["status"] in {"completed", "failed", "cancelled"}:
            return run
        sleep(0.05)
    raise AssertionError("Run did not settle")


def verify(root: Path, server: ThreadingHTTPServer):
    os.environ.update(DBFOX_RUNTIME_DIR=str(root / "runtime"), DBFOX_PRODUCT_RUNTIME="1",
                      DBFOX_DATABASE_URL="", DBFOX_ENGINE_TOKEN=token_hex(32))
    from engine import main
    from engine.agent.events import LIVE_STREAM_HUB
    from engine.db import SessionLocal
    from engine.models import AgentEvidenceRecord, AgentToolInvocation, AgentTurn, Project
    from engine.pi_host.bridge import PiHarness
    from verification.bench.capabilities.dbfox_data.direct.runtime import _invoke, _seed_database

    class Local:
        configured = True
        loaded_context = capabilities = None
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
        assert isinstance(main.app.state.agent_coordinator.harness, PiHarness)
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
        def conversation():
            created = client.post(root_url, json={
                "project_id": "p1", "resource_intents": [{"kind": "dbfox.data.database", "id": server.database_id}],
            }).raise_for_status().json()
            return created["session"]["id"]

        sid = conversation()
        cases = ("success", "success", "success", "live_input", "disconnect", "cancel")
        if getattr(server, "delivery", False):
            cases = ("inline_repair", "inline_unresolved", "cell_repair")
        first_run = None
        if server.catalog:
            cases = ("discover", "catalog_only", "catalog_wrong_db")
        if getattr(server, "workspace", False):
            cases = ("workspace_research", "workspace_invalid_batch")
        if getattr(server, "genui", False):
            cases = ("genui_both", "genui_prior_snapshot", "genui_forged_slot")
        for index, case in enumerate(cases):
            # GeneratedSurfaceTool accepts authorized snapshots from earlier runs of the same session.
            if case in {"genui_prior_snapshot", "cell_repair"} or case.startswith("inline_"):
                sid = conversation()
            server.drafted = False
            url = root_url + "/" + sid
            server.resume.clear()
            server.entered.clear()
            server.case = case
            server.prior = None
            server.searches = 0
            server.rejections = []
            payload = {
                "content": ("本账期净额有多少分？" if server.catalog else f"问题{index}：orders.total_cents 总计多少？"),
                "idempotency_key": f"question_{index}",
                "answer_requirements": {"evidence": "when_observed"}, "delivery_mode": "queue",
                "workspace_context": {}, "selected_artifact_ids": [],
            }
            if case.startswith("workspace_") or (case == "success" and index == 0):
                payload["content"] = "/skill:commerce-analysis " + payload["content"]
            if case.startswith("genui_"):
                payload["content"] = "生成订单金额筛选、计数及明细界面，保存并在对话中展示。"
            if case == "catalog_only":
                payload["answer_requirements"]["evidence"] = "required"
            if case == "success" and index == 2:
                payload.update(branch_from_run_id=first_run, thinking_level="off")
            if case == "live_input" or case.startswith("inline_"):
                payload.pop("answer_requirements")
            before = len(server.requests)
            with LIVE_STREAM_HUB.subscribe_session(sid) as live:
                response = client.post(url + "/inputs", json=payload)
                assert response.status_code == 202, response.text
                run_id = response.json()["run_id"]
                if index == 0:
                    first_run = run_id
                assert client.post(url + "/inputs", json=payload).json()["run_id"] == run_id
                if case == "live_input":
                    assert server.entered.wait(30)
                    for mode in ("steer", "follow_up"):
                        update = dict(payload, delivery_mode=mode, content="additional-" + mode,
                                      idempotency_key="message_" + mode)
                        assert client.post(url + "/inputs", json=update).raise_for_status().json()["run_id"] == run_id
                    server.resume.set()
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
                    business_turns = len(turns) - server.searches
                    if case == "live_input":
                        assert run["status"] == "completed" and len(requests) == 3, run
                        second = json.dumps(requests[1]["input"], ensure_ascii=False)
                        third = json.dumps(requests[2]["input"], ensure_ascii=False)
                        assert "问题1" not in second and "问题2" in second
                        assert "additional-steer" in second and "additional-follow_up" not in second
                        assert "additional-follow_up" in third and "natural-" in json.dumps(run["result"])
                        continue
                    if case in {"genui_prior_snapshot", "workspace_invalid_batch", "catalog_wrong_db"}:
                        assert run["status"] == "completed" and not evidence and server.rejections
                        assert "未取得可用证据。" in json.dumps(run["result"], ensure_ascii=False)
                        assert business_turns == 2
                    if case == "genui_both":
                        from engine.agent.repositories.artifact import ArtifactRepository

                        assert run["status"] == "completed" and business_turns == len(invocations) == 6, run
                        assert len(evidence) == 2 and server.snapshot_id in {row.artifact_id for row in evidence}
                        products = {a.id: a for a in ArtifactRepository(db).list_for_run(run_id)}
                        layout = products[server.surface_id]
                        assert layout.payload["source"] == server.snapshot_id
                        assert layout.relations[0].artifact_id == server.snapshot_id
                        assert layout.resource_refs == products[server.snapshot_id].resource_refs
                        assert chr(96) * 3 + "dbfox-ui-v2" in run["result"]["answer"]["text"]
                        assert "{{artifact:" + layout.id + "}}" in run["result"]["answer"]["text"]
                        frame = client.post(
                            f"/api/v1/artifacts/{server.snapshot_id}/representations/dbfox.dataframe.v1/read",
                            params={"session_id": sid}, json={"operation": "page", "parameters": {"page_size": 20}},
                        ).raise_for_status().json()
                        assert frame["consistency"] == "durable_snapshot"
                        field, = frame["payload"]["fields"]
                        assert field["name"] == "total_cents" and field["type"] == "integer", field
                        assert sorted(map(str, field["values"])) == ["1800", "4200"], field
                        source_evidence = next(row for row in evidence if row.artifact_id == server.snapshot_id)
                        assert json.loads(source_evidence.locator_json)["value"]["citation_index"] == 2
                    elif case == "genui_prior_snapshot":
                        assert getattr(server, "prior_attempt_sent", False), "Expected provider to attempt prior snapshot"
                        assert all(i.status in {"failed", "rejected"} for i in invocations)
                    elif case == "genui_forged_slot":
                        assert run["status"] == "failed" and not evidence and business_turns == len(invocations) == 5
                        assert run["error"]["code"] == "AGENT_DELIVERY_INCOMPLETE"
                    elif case == "workspace_research":
                        assert run["status"] == "completed" and business_turns == 6 and len(invocations) == 10, run
                        assert len(evidence) == 1 and evidence[0].artifact_id == server.result_id
                        assert all(i.status == "succeeded" for i in invocations)
                    elif case == "workspace_invalid_batch":
                        assert [r["error_code"] for r in server.rejections] == ["TOOL_RESOURCE_UNAVAILABLE"]
                        assert {(i.tool_name.split("__")[-1], i.status) for i in invocations} == {
                            ("schema_list", "succeeded"), ("schema_search", "rejected")}
                    elif case == "discover":
                        first = json.dumps(requests[0], ensure_ascii=False)
                        assert table not in first and column not in first
                        assert run["status"] == "completed" and len(requests) == len(invocations) == 6
                        assert len(evidence) == 1 and evidence[0].artifact_id == server.result_id
                        assert "8100" in evidence[0].label and "8100" in json.dumps(run["result"])
                        assert all(i.status == "succeeded" for i in invocations)
                    elif case == "cell_repair":
                        assert run["status"] == "completed" and len(requests) == len(invocations) == 4
                        assert [i.status for i in invocations].count("rejected") == 1
                        assert len(evidence) == 1 and evidence[0].label == "总计 6000 分。"
                        assert json.loads(evidence[0].locator_json)["value"]["result_cell"] == {
                            "row": 1, "column": "total", "value": "6000"}
                        assert "6666" not in json.dumps(run["result"])
                    elif case.startswith("inline_"):
                        assert len(requests) == 4
                        calls = [i.tool_name.split("__")[-1] for i in invocations]
                        assert calls.count("sql_execute_readonly") == calls.count("sql_validate") == 1
                        if case == "inline_repair":
                            assert run["status"] == "completed" and len(invocations) == 3
                            assert len(evidence) == 1 and evidence[0].artifact_id == server.result_id
                        else:
                            assert run["status"] == "failed" and len(invocations) == 2 and not evidence
                            assert run["error"]["code"] == "AGENT_DELIVERY_INCOMPLETE"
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
                        if index == 0:
                            initial = json.dumps(requests[0]["input"], ensure_ascii=False)
                            assert "先问清观察窗口" in initial and "skill name=" in initial
                            assert {"write", "edit", "bash", "powershell"}.isdisjoint(
                                tool["name"] for tool in requests[0]["tools"]
                            )
                        if index == 2:
                            branch = json.dumps(requests[0]["input"], ensure_ascii=False)
                            assert "问题0" in branch and "问题1" not in branch and "问题2" in branch
                        if index == 1:
                            first = json.dumps(requests[0]["input"], ensure_ascii=False)
                            assert "问题0" in first and "总计 6000 分" in first
                            assert "function_call_output" in first
                    else:
                        if case != "catalog_wrong_db":
                            assert run["status"] == ("cancelled" if case == "cancel" else "failed")
                        assert not evidence
                        if case == "catalog_wrong_db":
                            assert [r["error_code"] for r in server.rejections] == ["TOOL_RESOURCE_UNAVAILABLE"]
                            assert len(invocations) == 1 and invocations[0].status == "rejected"
                            records = [entry["message"] for t in turns for entry in json.loads(t.pi_entries_json or "[]")
                                       if entry.get("message", {}).get("role") == "toolResult"]
                            result, = [m for m in records if m["toolName"].endswith("__schema_list")]
                            assert result["isError"] is True and "structuredContent" not in result
                        if case == "disconnect":
                            # Pi 1.10 retries the interrupted provider stream three times.
                            # All attempts belong to one run, with no replay of tool calls.
                            assert len(requests) == 4 and not invocations
                            assert all(turn.run_id == run_id and turn.status == "failed" for turn in turns)
                        if case in {"wrong_db", "cancel"}:
                            assert len(requests) == 1 and not invocations
                        if case == "write":
                            assert all(not i.tool_name.endswith("sql_execute_readonly") for i in invocations)
                assert sha256(source.read_bytes()).digest() == digest
        if getattr(server, "genui", False):
            print("PASS: saved and transient UI, authorized Snapshot readback, foreign-session and forged-slot rejection")
        elif getattr(server, "workspace", False):
            print("PASS: native Skill expansion, durable multi-call turns, independent inspection and per-call admission")
        elif getattr(server, "delivery", False):
            print("PASS: Pi citation and result cell repair, no query replay and unresolved evidence rejection")
        elif server.catalog:
            print("PASS: dynamic schema discovery, aggregate, refusal for metadata-only and foreign scope")
        else:
            print("PASS: product HTTP entry, SDK streaming, SQLite, citations, history, provider retries, cancellation")


if __name__ == "__main__":
    if "--worker" not in sys.argv:
        import subprocess
        with TemporaryDirectory() as tmp:
            code = subprocess.call([sys.executable, "-m", "verification.testkit.pi_chat_smoke",
                                    *sys.argv[1:], "--worker", tmp])
        sys.exit(code)
    with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        server.delivery = "--delivery" in sys.argv
        server.genui = "--genui" in sys.argv
        server.workspace = server.genui or "--workspace" in sys.argv
        server.catalog = server.workspace or "--catalog" in sys.argv
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            verify(Path(sys.argv[-1]), server)
        finally:
            server.shutdown()
            import logging
            from engine.db import engine
            engine.dispose()
            logging.shutdown()
