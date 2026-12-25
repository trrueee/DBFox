"""Exercise DBFox through its actual FastAPI, Pi and OpenAI Chat provider boundaries."""

from __future__ import annotations

import argparse
import logging
from dataclasses import asdict
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer, HTTPServer
import json
import os
from pathlib import Path
from secrets import token_hex
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep

from fastapi.testclient import TestClient

from training.scenarios import Task, Table, collection, digest


PY_CHECK = """python -I -c "import csv,statistics; rows=list(csv.DictReader(open('latency.csv'))); x=[int(r['ms']) for r in rows if r['ok']=='1']; print(len(x),statistics.median(x),max(x))" """.strip()


def settled(client, url, rid, work):
    from engine.pi_host import interaction

    start = monotonic()
    while monotonic() - start < 300:
        prompt = interaction.current(rid)
        if prompt:
            interaction.respond(
                rid, prompt.id, work is not None and prompt.message == str(work) + "\n\n" + PY_CHECK
            )
        runs = client.get(url).raise_for_status().json()["runs"]
        row = next(r for r in runs if r["id"] == rid)
        if row["status"] in ("completed", "cancelled", "failed") or row["status"].startswith("waiting"):
            return row
        sleep(0.15)
    raise TimeoutError(rid)


SEED = 260811
UCI = "4bc40a2dca64044f855b22d7742dad3a75567c1c09dd37ab59a82f958fdf93d5"


def tasks(phase):
    if phase in ("transfer", "retain"):
        return [
            Task(
                "transfer",
                "cold-storage",
                "temperature-excursion",
                "freezer",
                "查库核对冷链超温的独立探头数。超温指温度严格高于合同上限，同一探头只算一次。",
                (
                    Table(
                        "sensor_log",
                        "probe TEXT, temp_c INTEGER",
                        [("x", -11), ("x", -9), ("y", -12), ("z", -8), ("p", -17)],
                    ),
                    Table("contract", "max_c INTEGER", [(-12,)]),
                    Table("old_limits", "max_c INTEGER", [(-18,)]),
                ),
                ("sensor",),
                "SELECT COUNT(DISTINCT probe) AS probes FROM sensor_log WHERE temp_c>(SELECT max_c FROM contract)",
                [{"probes": "2"}],
                "",
            ),
            Task(
                "transfer",
                "packing",
                "capacity-rounding",
                "cartons",
                "查库计算全部货品最少共需多少箱。按现行包装规格装箱，不同货号不能混装，尾箱也算一箱。",
                (
                    Table("cargo", "sku TEXT, pieces INTEGER", [("a", 174), ("b", 61), ("c", 40)]),
                    Table("pack_spec", "per_box INTEGER", [(10,)]),
                    Table("draft", "per_box INTEGER", [(20,)]),
                ),
                ("cargo",),
                "SELECT SUM((pieces+per_box-1)/per_box) AS boxes FROM cargo CROSS JOIN pack_spec",
                [{"boxes": "29"}],
                "",
            ),
        ]
    if phase == "enrich":
        return [
            Task(
                "train",
                "request-latency",
                "robust-estimation",
                "latency",
                "核对项目 latency.csv 和在线日志中成功请求的数量、中位耗时和最大耗时。用 Python 复核，记录异常值对统计的影响，供本批数据后续使用。",
                (
                    Table(
                        "request_log",
                        "ok INTEGER, ms INTEGER",
                        [(1, 8), (0, 999), (1, 10), (1, 6), (1, 70), (1, 9)],
                    ),
                    Table("sla", "ms INTEGER", [(120,)]),
                ),
                ("request",),
                "SELECT COUNT(*) AS n, AVG(ms) AS avg_ms, MAX(ms) AS max_ms FROM request_log WHERE ok=1",
                [{"n": "5", "avg_ms": "20.6", "max_ms": "70"}],
                "两端成功请求均为 5 条，最大 70 ms。文件的中位数是 9 ms，在线均值 20.6 ms 受长尾影响。汇总一致不能证明逐行一致。",
            )
        ]
    if phase == "teach":
        return [t for v in range(2) for t in collection(SEED, v) if t.split == "train"]
    if phase == "dev":
        return [t for t in collection(SEED, 0) if t.split == "validation"]
    data = Path("training/runs/uci")
    from training.commerce_data import checked_data
    import duckdb

    checked_data(data, UCI)
    with duckdb.connect() as conn:
        visits = conn.execute(
            "SELECT session_id,weekend::INT,purchased::INT FROM read_parquet(?) ORDER BY session_id",
            [str(data / "visits/sessions.parquet")],
        ).fetchall()
    return [
        Task(
            "test",
            "web-session",
            "conversion-gap",
            "uci-weekend",
            "真实访问样本中，周末访问有多少次，其中多少次购买？按访问计，不按顾客计。请查库核实。",
            (
                Table("visit_log", "sid INTEGER PRIMARY KEY, weekend INTEGER, purchased INTEGER", visits),
                Table("legacy_cart", "sid INTEGER, added INTEGER", [(1, 1)]),
            ),
            ("visit",),
            "SELECT COUNT(*) AS visits,SUM(purchased) AS orders FROM visit_log WHERE weekend=1",
            [
                {
                    "visits": str(sum(w for _, w, _ in visits)),
                    "orders": str(sum(p for _, w, p in visits if w)),
                }
            ],
            "",
        ),
        Task(
            "test",
            "cash-legs",
            "net-reversal",
            "refund",
            "按结算流水算最终入账金额（分），只计已入账的收款和冲销，金额均为正数。给出净额。",
            (
                Table(
                    "cash_leg",
                    "kind TEXT, posted INTEGER, cents INTEGER",
                    [
                        ("capture", 1, 3547),
                        ("capture", 0, 950),
                        ("reverse", 1, 381),
                        ("capture", 1, 813),
                        ("reverse", 0, 18),
                    ],
                ),
                Table("old_bill", "gross INTEGER", [(9300,)]),
            ),
            ("cash",),
            "SELECT SUM(CASE kind WHEN 'capture' THEN cents ELSE -cents END) AS net FROM cash_leg WHERE posted=1",
            [{"net": "3979"}],
            "",
        ),
        Task(
            "test",
            "bitemporal-price",
            "effective-join",
            "repricing",
            "How many cents were billed in total? Match each sale to the most recent tariff effective on or before its day.",
            (
                Table(
                    "sold",
                    "sku TEXT, day INTEGER, units INTEGER",
                    [("a", 2, 4), ("a", 5, 2), ("b", 5, 3)],
                ),
                Table(
                    "tariff",
                    "sku TEXT, since INTEGER, cents INTEGER",
                    [("a", 1, 173), ("a", 5, 152), ("b", 2, 319), ("a", 6, 98)],
                ),
                Table("list_price", "cents INTEGER", [(111,)]),
            ),
            ("tariff",),
            "SELECT SUM(s.units*t.cents) AS billed FROM sold s JOIN tariff t ON s.sku=t.sku "
            "WHERE t.since=(SELECT MAX(x.since) FROM tariff x WHERE x.sku=s.sku AND x.since<=s.day)",
            [{"billed": "1953"}],
            "",
        ),
    ]


NOTES = {
    "freezer": "合同表 contract 只有一行，max_c 为 -12 摄氏度。sensor_log.temp_c 与它单位一致，old_limits 已废止。",
    "cartons": "pack_spec 的唯一记录规定每箱 10 件，适用于 cargo 全部货号。draft 是草稿。",
    "refund": "经核对的财务口径：cash_leg 每行是一次动作，posted=1 才入账。capture 加，reverse 减，old_bill 已停用。",
    "repricing": "Verified data dictionary: price key = (sku, since). For each sold row use max(since) <= day for that SKU, then multiply by units. list_price is obsolete.",
    "uci-weekend": "数据字典：visit_log 一行代表一次访问，weekend=1 表示周末，purchased=1 表示成交。legacy_cart 不参与。",
}


def call(name, args):
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
            }
        ],
    }


def prior_session(task, database, body, write):
    names = {t["function"]["name"].split("__")[-1]: t["function"]["name"] for t in body["tools"]}
    turn = sum(m["role"] == "tool" for m in body["messages"])
    table = task.tables[0]
    if write and turn == 0:
        return call(names["tool_search"], dict(query="catalog_note", limit=1))
    if write and turn == 1:
        return call(
            names["catalog_note"],
            dict(
                database_id=database,
                action="record",
                table=table.name,
                topic="现行口径",
                applies_to="当前批次",
                resource_version="1:1",
                catalog_revision=1,
                finding=dict(
                    kind="observation",
                    columns=table.columns,
                    statement=NOTES[task.scenario],
                    basis="项目负责人确认的本批次规则。",
                ),
            ),
        )
    if not write and turn == 0:
        return call(names["schema_inspect"], dict(database_id=database, targets=[table.name]))
    return dict(role="assistant", content="核对结束。")


def teacher(task, database, body):
    names = {t["function"]["name"].split("__")[-1]: t["function"]["name"] for t in body["tools"]}
    replies = [m["content"] for m in body["messages"] if m["role"] == "tool"]
    steps = []
    for step in task.discovery:
        steps.append((step, {"queries": list(task.search)} if step == "schema_search" else {}))
    if task.invalid_sql:
        steps.append(("query_data", {"sql": task.invalid_sql}))
    steps.append(("schema_inspect", {"targets": task.targets}))
    steps.extend(("query_data", {"sql": sql}) for sql in (task.sql, task.check_sql) if sql)
    if task.scenario == "latency":
        steps.extend(
            [
                ("read", {"path": "latency.csv"}),
                ("powershell" if os.name == "nt" else "bash", {"command": PY_CHECK}),
                ("tool_search", {"query": "catalog_note", "limit": 1}),
                (
                    "catalog_note",
                    dict(
                        action="record",
                        table="request_log",
                        topic="长尾耗时",
                        applies_to="当前样本成功请求",
                        resource_version="1:1",
                        catalog_revision=1,
                        finding=dict(
                            kind="observation",
                            columns=["ms", "ok"],
                            statement="成功请求中最大值高于其余样本，均值可能高估典型耗时。",
                            basis="对照本批 CSV 的中位数与在线成功请求 AVG 和 MAX。",
                        ),
                    ),
                ),
                ("schema_inspect", {"targets": ["request_log"]}),
            ]
        )
    if len(replies) == len(steps):
        return {"role": "assistant", "content": task.answer}
    name, args = steps[len(replies)]
    return call(names[name], {"database_id": database, **args} if "__" in names[name] else args)


class Chat(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        env = self.server
        if (
            self.path != "/v1/chat/completions"
            or self.headers.get("Authorization") != "Bearer " + env.secret
        ):
            return self.send_error(403)
        try:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if not body["stream"] or body.get("model") != "dbfox-study" or env.secret in json.dumps(body):
                raise ValueError("Unexpected transport")
            interactive = getattr(env, "interactive", False)
            n = token_hex(8) if interactive else len(env.trace)
            if getattr(env, "control", None) is not None:
                target = prior_session(env.task, env.database, body, env.control)
                info = {}
            elif env.worker:
                if not interactive and n >= env.budget:
                    env.cut = True
                    return self.send_error(400, "Study turn budget")
                env.worker.stdin.write(json.dumps(body) + "\n")
                env.worker.stdin.flush()
                info = json.loads(env.worker.stdout.readline())
                if "error" in info:
                    raise ValueError(info["error"])
                target = info.pop("message")
                if not interactive and any(
                    c["function"]["name"] in {"read", "codemode"} for c in target.get("tool_calls", [])
                ):
                    env.cut = True
                    env.trace.append(
                        dict(messages=body["messages"], tools=body["tools"], target=target, **info)
                    )
                    return self.send_error(400, "Outside study permissions")
            else:
                target = teacher(env.task, env.database, body)
                info = {}
            for j, c in enumerate(target.get("tool_calls", [])):
                c["id"] = f"call_{n}_{j}"
            if not interactive:
                env.trace.append(
                    dict(messages=body["messages"], tools=body["tools"], target=target, **info)
                )
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()

            def stream(delta, reason=None):
                chunk = dict(
                    id=f"chatcmpl-{n}",
                    object="chat.completion.chunk",
                    model=body["model"],
                    choices=[dict(index=0, delta=delta, finish_reason=reason)],
                )
                self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())

            stream({"role": "assistant"})
            if target.get("content"):
                stream({"content": target["content"]})
            calls = target.get("tool_calls", [])
            for j, c in enumerate(calls):
                stream({"tool_calls": [dict(c, index=j)]})
            stream({}, "tool_calls" if calls else "stop")
            self.wfile.write(b"data: [DONE]\n\n")
        except Exception as exc:
            if not getattr(env, "interactive", False):
                env.error = repr(exc)
            self.send_error(400, "Research provider failed")


def run(client, server, root, task, env, note, credential, out):
    from engine.db import SessionLocal
    from engine.models import AgentRun, AgentMessage, AgentToolInvocation
    from sqlalchemy import select

    def post(path, **params):
        r = client.post("/api/v1/" + path, json=params)
        if r.status_code >= 400:
            raise ValueError((path, r.status_code, r.text[:500]))
        return r.json()

    key = f"{task.scenario}-{task.key[-6:]}-E{env}K{note}"
    source = root / (key + ".sqlite")
    task.materialize(source)
    before = sha256(source.read_bytes()).hexdigest()
    project = post("projects", name="Research", idempotency_key=key)["id"]
    refs = []
    database = None
    work = None
    if task.scenario == "latency":
        work = root.parent / "files"
        work.mkdir()
        (work / "latency.csv").write_text(
            "ok,ms\n" + "".join(f"{a},{b}\n" for a, b in task.tables[0].records)
        )
        binding = post(
            "dlcs/dbfox.workspace/operations/binding.create?project_id=" + project, root_path=str(work)
        )
        refs.append(dict(kind="dbfox.workspace.root", id=binding["id"]))
    if env:
        prefix = "dlcs/dbfox.data/operations/"
        profile = post(
            prefix + "profiles.create?project_id=" + project,
            name="Study",
            provider="sqlite",
            environment="test",
            is_read_only=True,
            initial_database_name=str(source),
            initial_database_display_name="Study",
        )
        database = profile["databases"][0]["id"]
        post(prefix + "catalog.refresh?project_id=" + project, database_id=database)
        refs.append(dict(kind="dbfox.data.database", id=database))
    question = task.question
    if task.scenario in ("refund", "repricing"):
        question += "\n" + json.dumps(
            {t.name + " (" + t.definition + ")": t.records for t in task.tables}
        )
    if note and task.split != "transfer":
        question += "\n" + NOTES[task.scenario]
    server.task, server.database = task, database
    sessions = set()

    def session(prompt, control=None):
        server.trace, server.error, server.cut, server.control = [], None, False, control
        sid = post("conversations", project_id=project, resource_intents=refs)["session"]["id"]
        if sid in sessions:
            raise ValueError("Repeated conversation")
        sessions.add(sid)
        path = "conversations/" + sid
        rid = post(
            path + "/inputs",
            content=prompt,
            idempotency_key=key if control is None else f"{key}-{control}",
            model_name="dbfox-study",
            llm_credential_id=credential,
            provider="openai-chat",
            api_base=f"http://127.0.0.1:{server.server_port}/v1",
        )["run_id"]
        result = settled(client, "/api/v1/" + path, rid, work)
        if server.error:
            raise RuntimeError(server.error)
        return rid, result

    def outcome(rid):
        with SessionLocal() as db:
            row = db.get(AgentRun, rid)
            answer = db.get(AgentMessage, row.assistant_message_id).content
            events = (
                select(AgentToolInvocation)
                .where(AgentToolInvocation.run_id == rid)
                .order_by(AgentToolInvocation.created_at)
            )
            return answer, [(i.tool_name, i.status) for i in db.scalars(events)]

    controls = []
    retention = None
    if task.split == "transfer":
        if note == 2:
            prior_id, prior = session(
                "项目负责人已核对本批规则，请保留供下次会话使用。" + NOTES[task.scenario]
            )
            prior_answer, prior_calls = outcome(prior_id)
            retention = dict(
                status=prior["status"],
                trace=server.trace,
                cut=server.cut,
                answer=prior_answer,
                calls=prior_calls,
            )
        for write in [True, False] if note == 1 else [False]:
            _, check = session(
                "记录本批口径。" + NOTES[task.scenario] if write else "检查表结构。", write
            )
            feedback = json.loads(server.trace[-1]["messages"][-1]["content"])
            if check["status"] != "completed" or feedback["status"] != "succeeded":
                raise ValueError(key)
            if not write:
                items = (feedback["facts"].get("agent_notes") or {}).get("items", [])
                if note != 2 and [i["finding"]["statement"] for i in items] != (
                    [NOTES[task.scenario]] if note else []
                ):
                    raise ValueError("Cross-session note mismatch")
            controls.append(server.trace)
    start = monotonic()
    rid, result = session(question)
    answer, calls = outcome(rid)
    if server.error or sha256(source.read_bytes()).hexdigest() != before:
        raise RuntimeError(server.error or "Source changed")
    report = dict(
        key=key,
        split=task.split,
        schema=task.schema_family,
        intent=task.intent_family,
        origin=UCI if task.scenario.startswith("uci-") else "synthetic",
        dataset=before,
        task_digest=digest(asdict(task)),
        status=result["status"],
        seconds=round(monotonic() - start, 2),
        answer=answer,
        calls=calls,
        cut=server.cut,
        expected=task.oracle,
        trace=server.trace,
        controls=controls,
        retention=retention,
    )
    (out / (key + ".json")).write_text(json.dumps(report, ensure_ascii=False), encoding="utf8")
    print(key, result["status"], calls, str(answer)[:100], report["seconds"], flush=True)


def serve(port, worker):
    from getpass import getpass
    from sys import stdin

    if not stdin.isatty():
        raise RuntimeError("Enter the temporary key in a terminal")
    with HTTPServer(("127.0.0.1", port), Chat) as server:
        server.interactive = True
        server.secret = getpass("Temporary local provider API key (32+ ASCII characters): ")
        if (
            not server.secret.isascii()
            or not server.secret.isprintable()
            or len(server.secret.strip()) < 32
        ):
            raise ValueError("Invalid key")
        server.worker = subprocess.Popen(
            worker + ["--interactive"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            encoding="utf8",
            env={k: v for k, v in os.environ.items() if not k.startswith("DBFOX_")},
        )
        try:
            server.serve_forever()
        finally:
            server.worker.terminate()
            server.worker.wait()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("phase", choices=["teach", "enrich", "dev", "test", "transfer", "retain", "serve"])
    p.add_argument("out", type=Path, nargs="?")
    p.add_argument("--port", type=int, default=18629)
    p.add_argument("--worker", nargs=argparse.REMAINDER)
    args = p.parse_args()
    if bool(args.worker) == (args.phase in ("teach", "enrich")):
        raise ValueError("Use a real model for dev/test and scripted references only for teach")
    if args.phase == "serve":
        return serve(args.port, args.worker)
    if not args.out:
        p.error("Missing output directory")
    args.out.mkdir(parents=True, exist_ok=False)
    for key in tuple(os.environ):
        if key.startswith("DBFOX_"):
            del os.environ[key]
    with TemporaryDirectory(ignore_cleanup_errors=True) as folder, ThreadingHTTPServer(
        ("127.0.0.1", 0), Chat
    ) as server:
        root = Path(folder).resolve() / "runtime"
        root.mkdir()
        os.environ.update(
            DBFOX_RUNTIME_DIR=str(root),
            DBFOX_ENGINE_TOKEN=token_hex(32),
            DBFOX_PRODUCT_RUNTIME="1",
            DBFOX_ALLOW_LOOPBACK_LLM_HTTP="1",
            DBFOX_PI_SMOKE_WAIT_SECONDS="300",
            DBFOX_DATABASE_URL="sqlite:///" + (root / "metadata.sqlite").as_posix(),
        )
        from engine import main as product
        from engine.security import credential_vault as vault

        vault._application_vault = vault.InMemoryCredentialVault()
        server.secret = token_hex(32)
        credential = vault.get_credential_vault().put(
            kind=vault.CredentialKind.LLM_API_KEY, secret=server.secret
        )
        server.budget = 6
        server.worker = (
            subprocess.Popen(
                args.worker,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                encoding="utf8",
                env={k: v for k, v in os.environ.items() if not k.startswith("DBFOX_")},
            )
            if args.worker
            else None
        )
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            with TestClient(product.app, headers={"X-Local-Token": product.LOCAL_SECURE_TOKEN}) as client:
                for task in tasks(args.phase):
                    arms = [(1, 0)]
                    if task.split == "transfer":
                        arms.append((1, 1))
                    if args.phase == "retain":
                        arms = [(1, 2)]
                    if task.split == "test":
                        arms = [
                            (e, k) for e in (1, 0) for k in (0, 1) if e or task.scenario != "uci-weekend"
                        ]
                    for e, k in arms:
                        run(client, server, root, task, e, k, credential, args.out)
        finally:
            server.shutdown()
            if server.worker:
                server.worker.stdin.close()
                server.worker.wait(timeout=60)
            logging.shutdown()


if __name__ == "__main__":
    main()
