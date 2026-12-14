"""Isolated Pi SDK and DBFox capture; the provider is a script, not a real model."""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
from secrets import token_hex
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import select

from verification.testkit import pi_chat_smoke as smoke
from .scenarios import Task, canonical, digest


def require(condition, message):
    if not condition:
        raise ValueError(message)


def decide(server, names, replies):
    """Scripted reference; don't use a bad validation request as a training target."""
    task = server.task
    seq = [(step, {"queries": list(task.search)} if step == "schema_search" else {})
           for step in task.discovery]
    if task.invalid_sql:
        seq.append(("sql_validate", {"sql": task.invalid_sql}))
    seq.append(("schema_inspect", {"targets": task.targets}))
    sources = []
    for query in [task.sql, *([task.check_sql] if task.check_sql else [])]:
        seq.append(("sql_validate", {"sql": query}))
        if len(replies) < len(seq):
            break
        validation = replies[len(seq)-1]["facts"]
        require(validation["can_execute"] is True, "Reference SQL rejected")
        seq.append(("sql_execute_readonly", {"validation_artifact_id": validation["validation_artifact_id"]}))
        if len(replies) < len(seq):
            break
        sources.append(replies[len(seq)-1]["facts"]["artifact_id"])
    if len(replies) == len(seq):
        seq.append(("submit_answer", {"parts": [{"text": task.answer, "citations": sources}]}))
        server.sources = sources
    name, args = seq[len(replies)]
    require(len(server.actions) == len(replies), "Out of order request")
    server.actions.append((name, args))
    server.responses = replies
    return names[name], args


def _record(server, client, root: Path, task: Task, runtime):
    from engine.db import SessionLocal
    from engine.models import AgentEvidenceRecord, AgentToolInvocation
    from verification.bench.capabilities.dbfox_data.commerce.runtime import Console

    path = root / f"{task.key}.sqlite"
    task.materialize(path)
    before = sha256(path.read_bytes()).hexdigest()
    console = Console(client, {})
    source = console.bind_existing(path, set(task.schema))
    server.task, server.requests, server.actions, server.sources = task, [], [], []
    url = "/api/v1/conversations"
    created = client.post(url, json={
        "project_id": console.project, "resource_intents": [
            {"kind": "dbfox.data.database", "id": source.database_id},
        ],
    }).raise_for_status().json()
    sid = created["session"]["id"]
    url += "/" + sid
    run_id = client.post(url + "/inputs", json={
        "content": task.question, "idempotency_key": "research-" + task.key,
        "answer_requirements": {"evidence": "when_observed"}, "delivery_mode": "queue",
        "workspace_context": {}, "selected_artifact_ids": [],
    }).raise_for_status().json()["run_id"]
    run = smoke.settled(client, url, run_id)
    print(task.key, "Pi-script", run["status"], "calls", len(server.actions), flush=True)
    require(run["status"] == "completed", "Reference run did not complete")
    require(before == sha256(path.read_bytes()).hexdigest(), "Synthetic source changed")
    with SessionLocal() as db:
        evidence = list(db.scalars(select(AgentEvidenceRecord).where(AgentEvidenceRecord.run_id == run_id)))
        invocations = list(db.scalars(select(AgentToolInvocation).where(AgentToolInvocation.run_id == run_id)))
        require(len(evidence) == len(server.sources) == (2 if task.check_sql else 1)
                and {row.artifact_id for row in evidence if row.session_id == sid} == set(server.sources),
                "Evidence not specific to this synthetic run")
        require(len(invocations) == len(server.requests) == len(server.actions)
                and all(i.status == "succeeded" for i in invocations)
                and Counter(i.tool_name.split("__")[-1] for i in invocations)
                == Counter(name for name, _ in server.actions), "Unmatched durable invocation")
    return project(task, server, runtime, source)


def project(task, server, runtime, source):
    """Select only synthetic facts; raw messages, engine IDs and provider payloads never leave RAM."""
    contracts = runtime.tools.provider_schemas(strict=False)
    require(all(request["tools"] == contracts for request in server.requests), "Tool schema drift")
    provider_names = {t["name"].split("__")[-1]: t["name"] for t in contracts}
    tools = [{"type": "function", "function": {
        k: t[k] for k in ("name", "description", "parameters")
    }} for t in contracts]
    events = []
    refs: dict[str, str] = {}
    columns = {table.name: table.columns for table in task.tables}
    expected = [task.oracle] + ([list(task.check_rows)] if task.check_sql else [])
    results = 0
    validation = None

    def new_ref(real):
        require(isinstance(real, str) and real and real not in refs, "Missing or reused reference")
        refs[real] = "artifact_" + digest([task.key, len(refs)])[:32]
        return refs[real]

    require(len(server.actions) == len(server.responses) + 1, "Missing observable output")
    for idx, (name, args) in enumerate(server.actions):
        f = server.responses[idx]["facts"] if idx < len(server.responses) else None
        output = None
        target = True
        if name == "schema_list":
            listing = [row["table_name"] for row in f["tables"]]
            require(not f["has_more"] and sorted(listing) == sorted(columns), "Missing fixture table")
            output = {"tables": [{"table_name": t} for t in listing], "has_more": False}
        elif name == "schema_search":
            matches = [{"table_name": row["table_name"], "column_name": row.get("column_name")}
                       for row in f["candidates"]]
            require(all(row["table_name"] in columns and (
                row["column_name"] is None or row["column_name"] in columns[row["table_name"]]
            ) for row in matches) and set(task.targets) <= {row["table_name"] for row in matches},
                    "Unverified or missing retrieval candidate")
            output = {"candidates": matches}
        elif name == "schema_inspect":
            items = []
            for inspected in f["inspections"]:
                data = inspected["details"]
                t = data["name"]
                fields = [{"name": c["name"], "type": c["type"]} for c in data["columns"]]
                require(t == inspected["target"] and [c["name"] for c in fields] == columns[t]
                        and all(c["type"] in ("TEXT", "INTEGER") for c in fields),
                        "Inspected fields disagree with fixture")
                items.append({"target": t, "details": {"name": t, "columns": fields}})
            require([i["target"] for i in items] == task.targets, "Wrong inspected tables")
            output = {"inspections": items}
        elif name == "sql_validate":
            target = args["sql"] != task.invalid_sql
            blocked = [] if target else ["schema_error"]
            require(f["can_execute"] is target and f["blocked_reasons"] == blocked
                    and not f["requires_confirmation"], "Unexpected SQL verdict")
            validation = f["validation_artifact_id"] if target else None
            output = {"can_execute": target, "blocked_reasons": blocked,
                      "validation_artifact_id": new_ref(f["validation_artifact_id"])}
        elif name == "sql_execute_readonly":
            require(validation and args["validation_artifact_id"] == validation == f["source_sql_artifact_id"],
                    "Not bound to the last approved validation")
            rows = expected[results]
            require(f["rows"] == rows and f["columns"] == list(rows[0])
                    and not f["truncated"] and f["row_count"] == f["returned_rows"] == len(rows)
                    and f["evidence_kind"] == "query_result", "Unexpected, partial or unverified result")
            args = {"validation_artifact_id": refs[validation]}
            output = {"rows": f["rows"], "artifact_id": new_ref(f["artifact_id"]),
                      "source_sql_artifact_id": refs[validation], "truncated": False}
            validation = None
            results += 1
        elif name == "submit_answer":
            require(f is None and results == len(expected) and args["parts"] == [
                {"text": task.answer, "citations": server.sources}
            ], "Wrong submission")
            args = {"parts": [{"text": task.answer, "citations": [refs[a] for a in server.sources]}]}
        else:
            raise ValueError("Unexpected action")
        events.append({"name": provider_names[name], "arguments": args, "feedback": output, "target": target})
    require(events[-1]["name"] == "submit_answer", "No final tool")
    system = runtime.system + '\nAuthorized database_id: "database_' + digest(task.key)[:32] + '"'
    receipt = {
        "case_id": task.key, "origin": "synthetic_pi_scripted", "real_model": False,
        "authority": "one_disposable_readonly_sqlite", "consent": "synthetic_local_research_only",
        "source_sha256": source.digest, "contract_sha256": digest(contracts), "system": system,
        "execution": "completed", "evidence_count": results, "events": events,
    }
    encoded = canonical(receipt)
    require(all(identifier not in encoded for identifier in [source.database_id, os.environ["DBFOX_ENGINE_TOKEN"], *refs]),
            "Unredacted identifier")
    return receipt, tools


def collect(tasks: list[Task]):
    require("engine.db" not in sys.modules and __debug__, "Use a fresh python -m training process")
    package = Path(__file__).resolve().parents[1] / "engine/pi_host/node_modules/@earendil-works/pi-coding-agent/package.json"
    require(json.loads(package.read_text())["version"] == "1.10.0", "Expected pinned Pi SDK")
    # No profile, ambient application state, external credentials, or system extension overrides.
    for key in tuple(os.environ):
        if key.startswith("DBFOX_"):
            os.environ.pop(key)
    with TemporaryDirectory(prefix="dbfox-synthetic-") as folder, \
            ThreadingHTTPServer(("127.0.0.1", 0), smoke.Fixture) as server:
        root = Path(folder).resolve()
        runtime = root / "runtime"
        os.environ.update(
            DBFOX_ENGINE_TOKEN=token_hex(32), DBFOX_RUNTIME_DIR=str(runtime), DBFOX_PI_CHAT="catalog",
            DBFOX_PRODUCT_RUNTIME="1", DBFOX_DATABASE_URL=f"sqlite:///{(runtime / 'metadata.sqlite').as_posix()}",
        )
        from engine import main
        from engine.db import DATABASE_URL
        from engine.pi_host.bridge import PiChatExecutor

        require(Path(str(DATABASE_URL).removeprefix("sqlite:///")).resolve() == runtime / "metadata.sqlite",
                "Metadata isolation failed")
        server.catalog = True
        server.case = "reference"
        profile = SimpleNamespace(model_name="fixture:local", model_digest="a"*64,
                                  context_length=32768, output_token_limit=4096)
        local = SimpleNamespace(configured=True, require_profile=lambda: profile, close=lambda: None,
                                endpoint=lambda: SimpleNamespace(api_base=f"http://127.0.0.1:{server.server_port}/v1"))
        headers = {"X-Local-Token": main.LOCAL_SECURE_TOKEN}
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            with patch.object(smoke, "catalog_call", decide), patch.object(main, "ManagedLocalModel", lambda *_: local), \
                    TestClient(main.app, headers=headers) as client:
                loop = main.app.state.agent_coordinator.run_loop
                require(isinstance(loop, PiChatExecutor) and loop.catalog, "Pi Catalog not active")
                return [_record(server, client, root, task, loop) for task in tasks]
        finally:
            server.shutdown()
