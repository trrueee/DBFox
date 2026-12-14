"""Offline Pi opt-in / history / Evidence gate, using the ordinary conversation HTTP API.

Run from repository root with `python -m verification.testkit.pi_mode_gate`.
Add --interrupt to kill only the temporary sidecar after SQL, then wait for its
real lease to expire. Synthetic SQLite and scripted Responses; no model inference.
"""

from __future__ import annotations

import argparse
from contextlib import asynccontextmanager, closing, contextmanager
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from multiprocessing import get_context
import os
from pathlib import Path
from secrets import token_hex
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep

import httpx

from verification.testkit.pi_chat_smoke import events

HOST = "127.0.0.1"
CATALOG = ("schema_list", "schema_search", "schema_inspect")
SQL = ("sql_validate", "sql_execute_readonly", "submit_answer")
SPAWN = get_context("spawn")


def record(case, **facts):
    print(json.dumps({"pass": case, **facts}, ensure_ascii=False), flush=True)


def sidecar(root, mode, token, provider_port, ready):
    # This is a spawned child, never the caller's environment or DBFox profile.
    keep = {key: os.environ[key] for key in ("PATH", "LANG", "SYSTEMROOT", "WINDIR") if key in os.environ}
    os.environ.clear()
    os.environ.update(keep, HOME=str(root), USERPROFILE=str(root), DBFOX_ENGINE_TOKEN=token,
                      DBFOX_PRODUCT_RUNTIME="1", DBFOX_RUNTIME_DIR=str(root))
    if mode:
        os.environ["DBFOX_PI_CHAT"] = mode
    import uvicorn
    from engine import main
    from engine.llm.endpoint_policy import ResolvedLlmEndpoint
    from engine.llm.local_model import LocalModelProfile, ManagedLocalModel

    class Local(ManagedLocalModel):
        def __init__(self, path):
            super().__init__(path)
            self.profile = LocalModelProfile(
                model_name="fixture:local", model_digest="a" * 64, model_size_bytes=1,
                executable=root / "ollama.exe", models_dir=root, state_dir=root,
                scratch_dir=root, context_length=32768,
            )
            self.configured = True

        def installation_error(self):
            return None

        def endpoint(self):
            return ResolvedLlmEndpoint(f"http://{HOST}:{provider_port}/v1", "http", HOST, provider_port, (HOST,))

    original_lifespan = main.app.router.lifespan_context

    @asynccontextmanager
    async def watched_lifespan(app):
        try:
            async with original_lifespan(app) as state:
                yield state
        except RuntimeError as exc:
            if str(exc) == "Pending Runs require their original chat runtime":
                ready.send("pending mode mismatch")
            raise

    class Observed(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets)
            if self.started:
                loop = main.app.state.agent_coordinator.run_loop
                ready.send((self.servers[0].sockets[0].getsockname()[1], type(loop).__name__,
                            getattr(loop, "catalog", False)))

    main.ManagedLocalModel = Local
    main.app.router.lifespan_context = watched_lifespan
    server = Observed(uvicorn.Config(main.app, host=HOST, port=0, access_log=False,
                                      log_level="critical", lifespan="on"))
    server.run()


class Responses(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        script = self.server
        try:
            assert self.path == "/v1/responses"
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert body["store"] is False and body["parallel_tool_calls"] is False
            assert script.token not in json.dumps(body)
            index = len(script.seen)
            script.seen.append(body["input"])
            script.total += 1
            names = {tool["name"].split("__")[-1]: tool["name"] for tool in body["tools"]}
            assert len(body["tools"]) == len(script.steps) and set(names) == set(script.steps)
            previous = [json.loads(obj["output"])["facts"] for obj in body["input"]
                        if obj.get("type") == "function_call_output"]
            assert len(previous) == index
            action = script.steps[index]
            if action == "schema_list":
                args = {"database_id": script.dbid}
            elif action == "schema_search":
                assert any(t["table_name"] == "orders" for t in previous[-1]["tables"])
                args = {"queries": ["net_cents"]}
            elif action == "schema_inspect":
                match = previous[-1]["candidates"][0]
                assert (match["table_name"], match["column_name"]) == ("orders", "net_cents")
                args = {"targets": [match["table_name"]]}
            elif action == "sql_validate":
                if previous:
                    assert previous[-1]["inspections"][0]["details"]["name"] == "orders"
                column = "net_cents" if previous else "total_cents"
                args = {"database_id": script.dbid, "sql": f"SELECT SUM({column}) AS total FROM orders"}
            elif action == "sql_execute_readonly":
                args = {"validation_artifact_id": previous[-1]["validation_artifact_id"]}
            else:
                rows = previous[-1]["rows"]
                assert len(rows) == 1 and int(rows[0]["total"]) == script.expected
                script.result = previous[-1]["artifact_id"]
                args = {"parts": [{"text": f"核对结果 {script.expected} 分。", "citations": [script.result]}]}
                if script.hold:
                    script.arrived.set()
                    assert script.release.wait(30)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for item in events(script.total, names[action], args, progress=False):
                self.wfile.write(("data: " + json.dumps(item) + "\n\n").encode())
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
        except ConnectionError:
            if not script.hold:
                script.errors.append("provider connection dropped")
        except Exception as exc:
            script.errors.append(type(exc).__name__)
            self.send_error(400)


@contextmanager
def running(root, script, mode, *, denied=False):
    receive, send = SPAWN.Pipe(duplex=False)
    script.token = token_hex(32)
    child = SPAWN.Process(target=sidecar, args=(root, mode, script.token, script.server_port, send))
    child.start()
    send.close()
    try:
        assert receive.poll(45), "startup timeout"
        info = receive.recv()
        if denied:
            assert info == "pending mode mismatch", "wrong mode admitted a pending run"
            child.join(15)
            assert not child.is_alive(), "rejected startup did not shut down"
            yield None, child
            return
        port, loop, catalog = info
        assert loop == ("PiChatExecutor" if mode else "RunLoop") and catalog == (mode == "catalog")
        with httpx.Client(base_url=f"http://{HOST}:{port}/api/v1/", headers={"X-Local-Token": script.token},
                          trust_env=False, timeout=15) as client:
            assert client.get("health").is_success
            record("cold_start", mode=mode or "unset", engine=loop, catalog=catalog)
            yield client, child
    finally:
        receive.close()
        if child.is_alive():
            child.terminate()
        child.join(20)
        if child.is_alive():
            child.kill()
            child.join(5)
            raise AssertionError("sidecar did not exit")
        child.close()


def post(client, path, **payload):
    return client.post(path, json=payload).raise_for_status().json()


def settled(client, path, rid, *, timeout=40):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        snapshot = client.get(path).raise_for_status().json()
        run = next(r for r in snapshot["runs"] if r["id"] == rid)
        if run["status"] in ("completed", "failed", "cancelled"):
            return snapshot, run["status"]
        sleep(0.1 if timeout <= 40 else 0.75)
    raise AssertionError("run did not settle")


def verify_receipt(client, path, rid, expected, result):
    endpoint = f"{path}/runs/{rid}"
    refs = client.get(endpoint + "/evidence").raise_for_status().json()
    assert len(refs) == 1 and refs[0]["run_id"] == rid and refs[0]["artifact_id"] == result
    artifacts = client.get(endpoint + "/artifacts").raise_for_status().json()
    query, = [a for a in artifacts if a["type"] == "dbfox.data.sql"]
    view, = [a for a in artifacts if a["type"] == "dbfox.data.result_view"]
    assert view["id"] == result and view["payload"]["sourceSqlArtifactId"] == query["id"]
    assert view["payload"]["queryFingerprint"] == query["payload"]["queryFingerprint"]
    data = post(client, f"artifacts/{result}/representations/dbfox.dataframe.v1/read",
                operation="page", parameters={"page": 1, "page_size": 5, "count_mode": "exact"})
    field, = [field for field in data["payload"]["fields"] if field["name"] == "total"]
    assert [int(n) for n in field["values"]] == [expected]
    return refs[0]["id"]


def inputs(tag):
    return {"content": f"QA-{tag}：核对订单金额（分）。", "idempotency_key": f"qa-{tag}",
            "answer_requirements": {"evidence": "required"}}


def action(client, script, path, tag, *, history=(), hold=False):
    script.steps = SQL if tag == "basic" else CATALOG + SQL
    script.expected = 9200 if tag == "basic" else 8100
    script.seen, script.hold = [], hold
    request = post(client, path + "/inputs", **inputs(tag))
    rid = request["run_id"]
    if hold:
        assert script.arrived.wait(30), "missing post-SQL barrier"
        assert len(script.seen) == 6 and not script.errors
        return rid, script.result
    snapshot, status = settled(client, path, rid)
    assert not script.errors, script.errors
    assert status == "completed" and len(script.seen) == len(script.steps)
    # The system prompt itself names validation_artifact_id; inspect only the
    # projected user/assistant history for raw artifact identifiers.
    first = json.dumps([item for item in script.seen[0]
                        if item.get("role") not in {"system", "developer"}], ensure_ascii=False)
    assert "function_call_output" not in first and "artifact_" not in first
    assert f"QA-{tag}" in first
    for mark, amount in (("initial", 8100), ("basic", 9200)):
        assert (f"QA-{mark}" in first) == (mark == tag or mark in history)
        assert (f"核对结果 {amount} 分。" in first) == (mark in history)
    finals = [entry["payload"] for entry in snapshot["items"] if entry["run_id"] == rid
              and entry["type"] == "message" and entry["payload"].get("phase") == "final_answer"]
    assert len(finals) == 1 and f"核对结果 {script.expected} 分。" in finals[0]["content"]
    evidence = verify_receipt(client, path, rid, script.expected, script.result)
    assert finals[0]["evidence"][0]["id"] == evidence
    record("authorized_read", tag=tag, prior_turns=history, amount=script.expected,
           run=rid, result=script.result, evidence=evidence, turns=len(script.seen))
    return rid, script.result, evidence


def sql_ledger(runtime):
    """Observe durable invocation identity and attempt count, never change the lease."""
    uri = (runtime / "data" / "dbfox_local.db").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        rows = db.execute(
            "SELECT run_id, id, attempt_count, status FROM agent_tool_invocations "
            "WHERE tool_name LIKE '%sql_execute_readonly' ORDER BY run_id"
        ).fetchall()
    assert all(attempts == 1 and status == "succeeded" for _, _, attempts, status in rows)
    assert len({rid for rid, *_ in rows}) == len(rows)
    return rows


def exercise(root, script, interrupt):
    source = root / "orders.sqlite"
    with sqlite3.connect(source) as db:
        db.executescript("""
            CREATE TABLE orders (id INTEGER PRIMARY KEY, total_cents INTEGER, net_cents INTEGER);
            INSERT INTO orders VALUES (1, 6100, 5200), (2, 3100, 2900);
        """)
    db.close()
    digest = sha256(source.read_bytes()).hexdigest()
    runtime = root / "runtime"
    runtime.mkdir()
    with running(runtime, script, None) as (client, _):
        project, other = [post(client, "projects", name=name, idempotency_key=name)["id"]
                          for name in ("project-a", "project-b")]
        prefix = "dlcs/dbfox.data/operations/"
        profile = post(client, prefix + f"profiles.create?project_id={project}", name="Orders",
                       provider="sqlite", environment="test", is_read_only=True,
                       initial_database_name=str(source), initial_database_display_name="Orders")
        script.dbid = profile["databases"][0]["id"]
        post(client, prefix + f"catalog.refresh?project_id={project}", database_id=script.dbid)
        scoped = [{"kind": "dbfox.data.database", "id": script.dbid}]
        path = "conversations/" + post(client, "conversations", project_id=project,
                                      resource_intents=scoped)["session"]["id"]
        denied = client.post("conversations", json={"project_id": other, "resource_intents": scoped})
        assert denied.status_code == 400 and denied.json()["code"] == "INVALID_RESOURCE_INTENT"
        assert script.total == 0
        record("foreign_resource_rejected", status=denied.status_code, provider_calls=script.total)
    with running(runtime, script, "catalog") as (client, _):
        initial, result, evidence = action(client, script, path, "initial")
        assert client.get(f"projects/{other}/artifacts/{result}").status_code == 404
        record("foreign_result_rejected", status=404)
    with running(runtime, script, "1") as (client, _):
        conflict = client.post(path + "/inputs", json=inputs("initial"))
        assert conflict.status_code == 400 and len(client.get(path).json()["runs"]) == 1
        assert script.total == 6
        record("incompatible_idempotency_fingerprint_rejected", status=400, provider_delta=0)
        basic, _, _ = action(client, script, path, "basic")
        before = sql_ledger(runtime)
        assert {rid for rid, *_ in before} == {initial, basic}
    with running(runtime, script, "catalog") as (client, child):
        assert post(client, path + "/inputs", **inputs("initial"))["run_id"] == initial
        assert verify_receipt(client, path, initial, 8100, result) == evidence
        assert len(client.get(path).json()["runs"]) == 2 and script.total == 9
        assert sql_ledger(runtime) == before
        record("catalog_reopen_same_receipt_no_replay", provider_delta=0, sql_attempt_delta=0)
        followup, fresh, _ = action(client, script, path, "followup", history=("initial",))
        assert fresh != result and followup != initial and script.total == 15
        expected_runs = {initial, basic, followup}
        if interrupt:
            pending, partial = action(client, script, path, "interrupt", hold=True)
            expected_runs.add(pending)
            child.kill()
            child.join(10)
            assert child.exitcode not in (None, 0)
            script.release.set()
        ledger = sql_ledger(runtime)
        assert {rid for rid, *_ in ledger} == expected_runs
    if interrupt:
        start = monotonic()
        with running(runtime, script, "1", denied=True):
            assert script.total == 21
            record("pending_catalog_denies_basic_owner", provider_delta=0)
        with running(runtime, script, "catalog") as (client, _):
            snapshot, status = settled(client, path, pending, timeout=170)
            assert status == "failed" and not any(
                entry["run_id"] == pending and entry["payload"].get("phase") == "final_answer"
                for entry in snapshot["items"] if entry["type"] == "message")
            endpoint = f"{path}/runs/{pending}"
            assert client.get(endpoint + "/evidence").raise_for_status().json() == []
            views = client.get(endpoint + "/artifacts").raise_for_status().json()
            assert [v["id"] for v in views if v["type"] == "dbfox.data.result_view"] == [partial]
            assert post(client, path + "/inputs", **inputs("interrupt"))["run_id"] == pending
            assert script.total == 21 and sql_ledger(runtime) == ledger
            record("interrupted_fail_closed_no_model_replay", sql_attempt_delta=0, real_wait_s=round(monotonic() - start, 2),
                   result=partial, status=status, provider_delta=0, evidence=0)
    with running(runtime, script, None) as (client, _):
        assert verify_receipt(client, path, initial, 8100, result) == evidence
        assert script.total == (21 if interrupt else 15) and not script.errors
    assert sql_ledger(runtime) == ledger
    assert sha256(source.read_bytes()).hexdigest() == digest
    record("default_reopen_original_evidence_no_replay", source_sha256=digest,
           provider_total=script.total, sql_attempts=len(ledger), sql_attempt_delta=0)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run with assertions enabled.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--interrupt", action="store_true")
    options = parser.parse_args()
    with TemporaryDirectory(prefix="dbfox-mode-") as temp, ThreadingHTTPServer((HOST, 0), Responses) as fixture:
        fixture.errors, fixture.total = [], 0
        fixture.arrived, fixture.release = Event(), Event()
        Thread(target=fixture.serve_forever, daemon=True).start()
        try:
            exercise(Path(temp), fixture, options.interrupt)
        finally:
            fixture.release.set()
            fixture.shutdown()
