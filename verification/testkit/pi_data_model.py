"""Local model comparison with a disposable project and public scikit-learn data."""
import argparse
from collections import Counter
from contextlib import closing
import csv
import gzip
import json
import os
from pathlib import Path
import re
from secrets import token_hex
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from verification.testkit.pi_chat_smoke import settled


def build(source, folder, extended):
    with closing(sqlite3.connect(source)) as db, db:
        with (folder / "iris.csv").open(encoding="utf8") as f:
            next(f)
            db.execute("CREATE TABLE plot_72(sepal_length, sepal_width, petal_length, petal_width, species)")
            db.executemany("INSERT INTO plot_72 VALUES (?,?,?,?,?)", csv.reader(f))
        for table, suffix in [("panel_28", "exercise"), ("panel_16", "physiological")]:
            with (folder / f"linnerud_{suffix}.csv").open(encoding="utf8") as f:
                headers = next(f).split()
                if not all(name.isalpha() for name in headers) or len(headers) != 3:
                    raise ValueError("Unexpected Linnerud columns")
                db.execute(f"CREATE TABLE {table}(subject_id INTEGER PRIMARY KEY, {', '.join(headers)})")
                db.executemany(f"INSERT INTO {table} VALUES (?,?,?,?)",
                               ((i, *line.split()) for i, line in enumerate(f, 1) if line.strip()))
        if extended:
            with (folder / "wine_data.csv").open(encoding="utf8") as f:
                next(f)
                db.execute("CREATE TABLE panel_54(alcohol, malic_acid, ash, alcalinity, magnesium, phenols, "
                           "flavanoids, nonflavanoid_phenols, proanthocyanins, intensity, hue, od, proline, class)")
                db.executemany("INSERT INTO panel_54 VALUES (" + ",".join("?"*14) + ")", csv.reader(f))
            with gzip.open(folder / "digits.csv.gz", "rt") as f:
                db.execute("CREATE TABLE panel_83(" + ",".join(f"pixel_{i}" for i in range(64)) + ",class)")
                db.executemany("INSERT INTO panel_83 VALUES (" + ",".join("?"*65) + ")", csv.reader(f))


def driver(db, params):
    """Python driver baseline. No model-supplied SQL or executable text."""
    tables = dict(db.execute("SELECT name,sql FROM sqlite_schema WHERE type='table' ORDER BY name"))
    if not params:
        return list(tables.values())
    counts = []
    for side in ("left", "right"):
        table, key = params.get(side), params.get("key")
        if table not in tables or key not in {c[1] for c in db.execute(f'PRAGMA table_info("{table}")')}:
            return "Unknown table or key"
        counts.append(Counter(v for v, in db.execute(f'SELECT "{key}" FROM "{table}"') if v is not None))
    left, right = counts
    return dict(left_nonnull=left.total(), right_nonnull=right.total(), left_keys=len(left),
                right_keys=len(right), inner_rows=sum(left[k]*right[k] for k in left.keys() & right.keys()))


def distractors(source, snapshot):
    """Read identifiers only. Never execute downloaded DDL."""
    ddl = snapshot.read_text(encoding="utf8")
    tables = re.findall(r"^CREATE TABLE ([a-z_0-9]+) \(\n(.*?)^\)", ddl, re.M | re.S)
    with closing(sqlite3.connect(source)) as db, db:
        count = columns = 0
        for table, body in sorted(tables)[::12]:
            names = re.findall(r"^    ([a-z][a-z_0-9]*) ", body, re.M)
            if names:
                fields = ", ".join(f'"{n}"' for n in names)
                db.execute(f'CREATE TABLE "{table}"({fields})')
                count += 1
                columns += len(names)
        print("additional tables and columns", count, columns, flush=True)


def compare(root, args):
    os.environ.update(DBFOX_RUNTIME_DIR=str(root / "runtime"), DBFOX_PRODUCT_RUNTIME="1",
                      DBFOX_DATABASE_URL="", DBFOX_ENGINE_TOKEN=token_hex(32),
                      DBFOX_PI_SMOKE_WAIT_SECONDS="300" if args.python_pair else "180")
    from engine import main
    from engine.pi_host.transport import Host

    source = root / "source.sqlite"
    if args.python_pair:
        with closing(sqlite3.connect(source)) as db, db:
            for i in range(300):
                column = {28: "Chins", 16: "Pulse"}.get(i, f"metric_{i}")
                db.execute(f"CREATE TABLE panel_{i}(subject_id INTEGER PRIMARY KEY, {column} INT)")
                db.executemany(f"INSERT INTO panel_{i} VALUES (?,?)", [(j, i*j) for j in range(1,21)])
    else:
        build(source, args.data, args.extended)
    if args.gitlab:
        distractors(source, args.gitlab)
    if args.profile:
        from engine.llm.local_model import ManagedLocalModel

        local = ManagedLocalModel(args.profile)
        for directory in ("state", "scratch"):
            (root / directory).mkdir()
        local.profile = local.require_profile().model_copy(update={
            "state_dir": root / "state", "scratch_dir": root / "scratch",
            **({"context_length": args.pair_context} if args.pair_context else {}),
        })
    else:
        endpoint = f"http://127.0.0.1:{args.port}"
        if args.ollama:
            model = "qwen3.5:4b-q4_K_M"
            models = httpx.get(endpoint + "/api/tags", trust_env=False).raise_for_status().json()["models"]
            digest = next(m["digest"] for m in models if m["name"] == model)
        else:
            model, digest = "qwen", "a"*64
        profile = SimpleNamespace(model_name=model, model_digest=digest,
                                  context_length=args.context if args.ollama else 32768, output_token_limit=args.max_tokens)
        local = SimpleNamespace(configured=True, loaded_context=None, capabilities=None,
                                require_profile=lambda: profile, close=lambda: None,
                                endpoint=lambda: SimpleNamespace(api_base=f"http://127.0.0.1:{args.port}/v1"))
    send, receive = Host.send, Host.receive

    def configure(host, msg):
        if args.python_pair:
            if "tools" in msg:
                tools = [dict(name="python", description="Run Python 3.12. Use db.execute(sql) directly. db is already connected to the read-only SQLite database /source.sqlite. Fresh interpreter per call. Use print for output.",
                              parameters={"type":"object","properties":{"code":{"type":"string"}},"required":["code"]})]
                if not generic:
                    tools.extend(t for t in msg["tools"] if t["name"] in msg["active"] and t.get("local") in {"schema_search","schema_inspect"})
                    assert len(tools) == 3
                msg["tools"] = tools
                active[:] = [t["name"] for t in tools]
                msg["guidance"] = ["Use tools to check the database. Answer in plain text only."]
            if "active" in msg:
                msg["active"] = active
            if "output" in msg:
                observations.append(msg["output"])
            return send(host, msg)
        if args.product:
            if "active" in msg:
                print("product", json.dumps(dict(
                    context=msg.get("context"), capabilities=msg.get("capabilities"),
                    registered=len(msg["tools"]) if "tools" in msg else None,
                    eligible=msg["active"],
                    guidance_chars=sum(map(len, msg.get("guidance", []))),
                    facts_chars=len(msg["facts"]), source_visible=database in msg["facts"],
                )), flush=True)
            if "output" in msg:
                observations.append(msg["output"])
                try:
                    value = json.loads(msg["output"])
                except (ValueError, TypeError):
                    value = None
                facts = value.get("facts") if isinstance(value, dict) else None
                if isinstance(value, dict):
                    outcomes.append(value.get("error_code") or value.get("status"))
                    if isinstance(facts, dict) and "can_execute" in facts:
                        admissions.append(facts["can_execute"])
                if isinstance(facts, dict) and facts.get("artifact_id"):
                    artifacts.add(facts["artifact_id"])
            return send(host, msg)
        if "tools" in msg:
            msg["tokens"] = args.max_tokens
            if not args.ollama:
                msg["api"] = "openai-completions"
            if generic or args.ablate:
                additions = {"schema_search", "schema_inspect"} if args.with_inspect else {"schema_search"}
                extra = [t for t in msg["tools"] if t["name"].split("__")[-1] in additions]
                msg["tools"] = [dict(name="sqlite_schema", description="Return SQLite tables and columns via Python sqlite3.",
                                     parameters={"type": "object", "properties": {}, "required": []})]
                if pair or args.ablate:
                    names = ["left", "right", "key"]
                    msg["tools"].append(dict(name="sqlite_counts",
                        description="Python sqlite3 Counter: count non-null rows, unique keys and inner join rows "
                                    "for left and right tables on the same key column.",
                        parameters={"type": "object", "properties": {k: {"type": "string"} for k in names},
                                    "required": names}))
                if not generic:
                    msg["tools"].extend(extra)
            else:
                choices = ["schema_search", "sql_validate", "sql_execute_readonly", "submit_answer"] if pair else ["schema_search"]
                msg["tools"] = [t for t in msg["tools"] if t["name"].split("__")[-1] in choices]
            active[:] = [t["name"] for t in msg["tools"]]
            for t in msg["tools"]:
                if t["name"].endswith("__sql_validate"):
                    print("profile schema", json.dumps(t["parameters"]["properties"]["profile"]), flush=True)
            if args.ablate:
                assert len(active) == (2 if generic else 2 + len(additions))
            else:
                assert len(active) == ((2 if generic else 4) if pair else 1)
            msg["guidance"] = (["Use schema and calculation tools. Cite results via submit_answer if available."]
                               if pair else ["Use the supplied schema tool to look up metadata, then answer in plain text."])
            if args.ablate:
                msg["guidance"] = ["Use tools to check the database. Answer in plain text only."]
            elif args.codemode and pair:
                msg["prompt"] += (" Use codemode to compose the tools in JavaScript. " + (
                                      "Use sqlite_schema then sqlite_counts. Parse their JSON text." if generic else
                                      "Use await tools[name](args) directly. Use schema_search with queries ['Chins','Pulse']. Pass facts.sql_validate_input "
                                      "unchanged as the argument object to sql_validate, never stringify profile. "
                                      "Use sql_execute_readonly with database_id and validation_artifact_id. "
                                      "Include artifact_id in text output, then cite with submit_answer."))
            elif args.guided and pair:
                msg["prompt"] += (" You must execute the measurement after schema discovery. "
                                  + ("Use sqlite_counts, then answer directly." if generic else
                                     "Call sql_validate with profile (left and right each have table and columns), "
                                     "then sql_execute_readonly with the validation_artifact_id. Cite that result "
                                     "via submit_answer."))
            if args.guided and not pair:
                parameters = {} if generic else {"database_id": database, "queries": [field]}
                name = active[0]
                call = json.dumps({"name": name, "arguments": parameters})
                msg["prompt"] += f" First call exactly <tool_call>{call}</tool_call> then use the result."
        if "active" in msg:
            msg["active"] = active
        if "output" in msg:
            observations.append(msg["output"])
            if "sql_validate_input" in msg["output"]:
                print("Received sql_validate_input", flush=True)
            if "inner_rows" in msg["output"]:
                facts = json.loads(msg["output"]).get("facts", {})
                if facts.get("rows"):
                    artifacts.add(facts.get("artifact_id"))
                    print("measured", facts["rows"][0].get("inner_rows"), flush=True)
        send(host, msg)

    def trace(host, deadline):
        while True:
            event = receive(host, deadline)
            kind = event["type"]
            if args.product:
                # A Pi-native call or argument error need not cross the desktop RPC.
                # Record only the tool identity and the error flag, never its payload.
                for entry in event.get("entries", []):
                    msg = entry.get("message", {})
                    if msg.get("role") == "toolResult" and msg.get("isError"):
                        pi_errors.append(msg["toolName"].split("__")[-1])
            if kind == "turn":
                usage.append(event["usage"])
                reasons.append(event["reason"])
                calls.extend(t["name"] for t in event["calls"])
                for tool in event["calls"]:
                    if tool["name"].endswith("__schema_search"):
                        print("queries", tool["arguments"].get("queries"), flush=True)
                    if tool["name"].endswith("__sql_validate"):
                        print("validation types", {k: type(v).__name__ for k, v in tool["arguments"].items()},
                              flush=True)
                    if tool["name"] == "submit_answer":
                        parts = tool["arguments"].get("parts")
                        print("parts", type(parts).__name__, flush=True)
                        if args.product:
                            from engine.agent.answer_submission import AnswerSubmission
                            from pydantic import ValidationError
                            try:
                                AnswerSubmission.model_validate(tool["arguments"])
                            except ValidationError as exc:
                                submission_errors.append([(e["loc"], e["type"]) for e in exc.errors()][:4])
                        if isinstance(parts, list):
                            for part in parts:
                                if isinstance(part, dict):
                                    refs = part.get("citations")
                                    print("citations", type(refs).__name__, refs if not refs else
                                          [r in artifacts for r in refs if isinstance(r, str)]
                                          if isinstance(refs, list) else "invalid", flush=True)
            elif kind == "start":
                if not args.product and len(usage) >= (6 if pair else 4):
                    raise RuntimeError("Experiment turn limit")
                answer.clear()
            elif kind == "text_delta":
                answer.append(event["delta"])
            if kind == "invoke" and args.python_pair and event["name"] == "python":
                from verification.testkit.pi_python_worker import evaluate
                if args.pair_cpu:
                    httpx.post(local.endpoint().api_base.removesuffix("/v1") + "/api/generate",
                               json={"model": local.profile.model_name, "keep_alive": 0},
                               trust_env=False, timeout=30).raise_for_status()
                output = evaluate(args.python_pair, source.read_bytes(), event["args"]["code"])
                print("python output", output[-150:], flush=True)
                observations.append(output)
                send(host, dict(id=event["id"], output=output, durable=output, terminal=False))
                continue
            if kind == "invoke" and args.product:
                invoked.append(event["name"].split("__")[-1])
            if kind == "invoke" and event["name"] == "submit_answer":
                answer.extend(p.get("text", "") for p in event["args"].get("parts", []) if isinstance(p, dict))
            elif not args.product and kind == "invoke" and event["name"] in {"sqlite_schema", "sqlite_counts"}:
                with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as db:
                    output = json.dumps(driver(db, event["args"] if event["name"] == "sqlite_counts" else {}))
                observations.append(output)
                send(host, dict(id=event["id"], output=output, durable=output, terminal=False))
                continue
            return event

    with patch.object(main, "ManagedLocalModel", return_value=local), patch.object(Host, "send", configure), \
            patch.object(Host, "receive", trace), TestClient(
                main.app, headers={"X-Local-Token": main.LOCAL_SECURE_TOKEN}
            ) as client:
        def post(path, **data):
            return client.post("/api/v1/" + path, json=data).raise_for_status().json()

        project = post("projects", name="field study", idempotency_key="model")["id"]
        prefix = "dlcs/dbfox.data/operations/"
        profile_data = post(prefix + f"profiles.create?project_id={project}", name="Study",
                            provider="sqlite", environment="test", is_read_only=True,
                            initial_database_name=str(source), initial_database_display_name="Study")
        database = profile_data["databases"][0]["id"]
        post(prefix + f"catalog.refresh?project_id={project}", database_id=database)
        tasks = [("pair", "panel_28 panel_16 subject_id 20")] if args.extended else [
            ("petal_width", "plot_72"), ("Pulse", "panel_16")]
        if args.ablate or args.product:
            tasks = [("petal_width", "plot_72"), ("pair", "panel_28 panel_16 subject_id 20")]
        if args.python_pair:
            tasks = tasks[1:]
        for i, (field, expected) in enumerate(tasks):
            pair = field == "pair"
            first = (i % 2 == 0) != bool(args.gitlab)
            arms = (False,) if args.product and not args.python_pair else (first, not first)
            if args.python_only:
                arms = (True,)
            for generic in arms:
                active, calls, usage, observations, answer, reasons = [], [], [], [], [], []
                invoked, outcomes, admissions = [], [], []
                pi_errors, submission_errors = [], []
                artifacts = set()
                session = post("conversations", project_id=project, resource_intents=[
                    {"kind": "dbfox.data.database", "id": database}
                ])["session"]["id"]
                path = "conversations/" + session
                question = (f"Use the schema tool to find the table containing column {field}. "
                            "Return only its table name. Do not read data rows.")
                if pair:
                    question = ("Find the tables containing Chins and Pulse. Check whether they can be linked "
                                "by participant without multiplying rows. Measure the actual inner join count. "
                                "Return the two table names in that order, shared key and inner row count, "
                                "space-separated. Do not return raw data.")
                start = monotonic()
                rid = post(path + "/inputs", content=question, idempotency_key="discover")["run_id"]
                run = settled(client, "/api/v1/" + path, rid)
                elapsed = monotonic() - start
                evidence = client.get(f"/api/v1/{path}/runs/{rid}/evidence").raise_for_status().json()
                response = "".join(answer).strip()
                arm = "product" if args.product else "sqlite3" if generic else "sqlite3+data" if args.ablate else "data"
                if args.python_pair:
                    arm = "python" if generic else "python+schema"
                print(json.dumps(dict(field=field, arm=arm,
                                      seconds=round(elapsed, 2), status=run["status"], evidence=len(evidence),
                                      error_code=(run.get("error") or {}).get("code"),
                                      invoked=invoked, outcomes=outcomes, can_execute=admissions,
                                      pi_errors=pi_errors, submission_errors=submission_errors,
                                      input_tokens=[u["input"] + u["cacheRead"] + u["cacheWrite"] for u in usage],
                                      cited_result=any(e["artifact_id"] in artifacts for e in evidence),
                                      calls=calls, turns=len(usage), reasons=reasons,
                                      observation_chars=sum(map(len, observations)),
                                      output_tokens=[u["output"] for u in usage],
                                      tokens=sum(u["totalTokens"] for u in usage),
                                      correct=run["status"] == "completed" and response == expected
                                      and (not pair or args.python_pair is not None or any("inner_rows" in o for o in observations))
                                      and all(any(word in o for o in observations) for word in expected.split()),
                                      preview=response.replace(database, "<db>")[:400])), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path)
    parser.add_argument("--python-pair", type=Path)
    parser.add_argument("--pair-context", type=int)
    parser.add_argument("--pair-cpu", action="store_true", help="Use CPU and unload Ollama during Python calls")
    parser.add_argument("--python-only", action="store_true", help="Rerun just the Python baseline")
    parser.add_argument("--port", type=int, default=18752)
    parser.add_argument("--guided", action="store_true")
    parser.add_argument("--ollama", action="store_true")
    parser.add_argument("--extended", action="store_true")
    parser.add_argument("--codemode", action="store_true")
    parser.add_argument("--max-tokens", type=int, default=384)
    parser.add_argument("--context", type=int, default=8192)
    parser.add_argument("--ablate", action="store_true")
    parser.add_argument("--product", action="store_true", help="Observe the desktop Pi loadout without rewriting it")
    parser.add_argument("--with-inspect", action="store_true")
    parser.add_argument("--gitlab", type=Path)
    parser.add_argument("--profile", type=Path, help="Use a managed Ollama profile with isolated runtime state")
    parser.add_argument("--worker", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if (args.pair_cpu or args.python_only) and not args.python_pair:
        parser.error("--pair-cpu and --python-only require --python-pair")
    if args.pair_context is not None and (not args.python_pair or args.pair_context < 1):
        parser.error("--pair-context requires --python-pair and a positive integer")
    if args.python_pair:
        if not args.profile or args.gitlab or args.data:
            parser.error("Synthetic Python comparison requires --profile and no external datasets")
        args.product = True
    elif not args.data:
        parser.error("Provide --data")
    if args.profile:
        if not args.product or any(arg.split("=")[0] in {"--port", "--context", "--max-tokens"} for arg in sys.argv):
            parser.error("--profile requires --product without fixture overrides")
        args.ollama = True
    if args.product and (not args.ollama or args.ablate or args.guided or args.codemode or args.extended or args.with_inspect):
        parser.error("Product inspection requires --ollama and unmodified tool configuration")
    if args.ablate and (args.guided or args.codemode or args.extended):
        parser.error("Ablation uses identical instructions and a fixed task set")
    if args.worker:
        if args.pair_cpu:
            from engine.llm.local_model import local_environment
            with patch("engine.llm.local_model.local_environment",
                       lambda values: dict(local_environment(values), CUDA_VISIBLE_DEVICES="-1")):
                compare(args.worker, args)
        else:
            compare(args.worker, args)
    else:
        with TemporaryDirectory() as tmp:
            sys.exit(subprocess.call([sys.executable, "-m", "verification.testkit.pi_data_model",
                                      *sys.argv[1:], "--worker", tmp]))
