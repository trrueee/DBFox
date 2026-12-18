"""Offline Pi + DBFox contract, *not* an autonomous model benchmark.

Use a fresh process. A loopback script drives the SDK against a synthetic
publication. Only actual SQL results can support an answer, never a dictionary.
"""
from __future__ import annotations

from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
from secrets import token_hex
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import select

from engineering.local_job import digest, file_hash
from verification.bench.capabilities.dbfox_data.commerce.job.fixture import create, jobs
from verification.testkit import pi_chat_smoke as smoke


def decide(env, names, replies):
    # Deliberately scripted. Neither the question nor the initial system prompt
    # gives the model the registered field names, guide or any result amount.
    if not replies:
        assert "reconcile-net-sales" not in json.dumps(env.requests[-1])
        return names["schema_list"], {}
    tables = replies[0]["facts"]["tables"]
    assert {t["table_name"] for t in tables} == {"mart_stock", "mart_day"}
    if len(replies) == 1:
        return names["schema_inspect"], {"targets": [t["table_name"] for t in tables]}
    guide = replies[1]["facts"].get("published_guide")
    if env.case == "same_file_other_project":
        assert guide is None
    else:
        assert guide["job_id"] == env.job_id and guide["name"] == "reconcile-net-sales"
        assert "均不代表利润" in guide["method"] and "rows" not in guide
        assert env.unrelated not in json.dumps(guide)
    env.inspected = True
    if env.case != "compare":
        # A real Console Artifact from a different session is still not evidence.
        return names["submit_answer"], {"parts": [{"text": "未核算。", "citations": [env.unrelated]}]}
    if len(replies) == 2:
        fields = [m["field"] for m in guide["measures"]]
        assert fields == ["cohort_net_cent", "cash_net_cent"] and guide["table"] == "mart_day"
        return names["sql_validate"], {
            "sql": f'SELECT SUM({fields[0]}) AS cohort, SUM({fields[1]}) AS cash FROM {guide["table"]}',
        }
    if len(replies) == 3:
        return names["sql_execute_readonly"], {"validation_artifact_id": replies[2]["facts"]["validation_artifact_id"]}
    assert len(replies) == 4
    result = replies[3]["facts"]
    assert result["rows"] == [{"cohort": "8100", "cash": "7600"}], result["rows"]
    env.result_id = result["artifact_id"]
    assert env.result_id != env.unrelated
    return names["submit_answer"], {"parts": [{"text": "原订单净额 8100 分，净现金流 7600 分。",
                                               "citations": [env.result_id]}]}


def verify(root: Path, server: ThreadingHTTPServer) -> None:
    create(root)
    job = jobs(root, "base", publish=True)
    record = job.run(digest(job.plan))
    assert record["state"] == "succeeded"
    projection = root / record["version_dir"] / "projection.sqlite"
    for name in ("DBFOX_TESTING", "DBFOX_ALLOW_GUARDRAIL_BYPASS", "DBFOX_BYPASS_CONFIRMATION",
                 "DBFOX_SYSTEM_DLC_DIR", "DBFOX_SYSTEM_DLC_MANIFEST"):
        os.environ.pop(name, None)
    child = subprocess.run([sys.executable, "-m", "verification.bench.capabilities.dbfox_data.commerce.job",
                            "readback", str(root)], capture_output=True, encoding="utf-8", timeout=90, check=True)
    receipt = json.loads(child.stdout)
    runtime = root / ("readback_" + job.job_id) / "runtime"
    os.environ.update(DBFOX_ENGINE_TOKEN=token_hex(32), DBFOX_RUNTIME_DIR=str(runtime),
                      DBFOX_PRODUCT_RUNTIME="1", DBFOX_DATABASE_URL=f"sqlite:///{(runtime / 'metadata.sqlite').as_posix()}")
    assert "engine.db" not in sys.modules
    from engine import main
    from engine.db import SessionLocal
    from engine.models import AgentEvidenceRecord
    from engine.pi_host.bridge import PiHarness
    from verification.bench.capabilities.dbfox_data.direct.runtime import _invoke

    profile = SimpleNamespace(model_name="fixture:local", model_digest="a" * 64,
                              context_length=32768, output_token_limit=4096)
    local = SimpleNamespace(configured=True, loaded_context=None, capabilities=None,
                            require_profile=lambda: profile, close=lambda: None,
                            endpoint=lambda: SimpleNamespace(api_base=f"http://127.0.0.1:{server.server_port}/v1"))
    server.job_id = job.job_id
    server.unrelated = receipt["tables"]["mart_day"]["artifact_ids"][2]
    server.catalog = True
    headers = {"X-Local-Token": main.LOCAL_SECURE_TOKEN}
    with patch.object(main, "ManagedLocalModel", lambda *_: local), TestClient(main.app, headers=headers) as client:
        assert isinstance(main.app.state.agent_coordinator.harness, PiHarness)
        snapshot = main.get_active_runtime_snapshot()
        other = receipt["other_project"]
        duplicate = _invoke(snapshot, other, "profiles.create", {
            "name": "Copy", "provider": "sqlite", "environment": "test", "is_read_only": True,
            "initial_database_name": str(projection), "initial_database_display_name": "Copy",
        }).databases[0].id
        _invoke(snapshot, other, "catalog.refresh", {"database_id": duplicate})
        url = "/api/v1/conversations"
        for case in ("compare", "metadata_only", "same_file_other_project"):
            server.case, server.requests, server.inspected = case, [], False
            project, database = (other, duplicate) if case == "same_file_other_project" else (
                receipt["dbfox_project"], receipt["database_id"],
            )
            response = client.post(url, json={"project_id": project, "resource_intents": [
                {"kind": "dbfox.data.database", "id": database},
            ]}).raise_for_status()
            conversation = url + "/" + response.json()["session"]["id"]
            run_id = client.post(conversation + "/inputs", json={
                "content": "本期按付款归属和按实际收付算，两个净额各是多少？", "idempotency_key": "question_" + case,
                "delivery_mode": "queue", "answer_requirements": {"evidence": "when_observed"},
                "workspace_context": {}, "selected_artifact_ids": [],
            }).raise_for_status().json()["run_id"]
            run = smoke.settled(client, conversation, run_id)
            assert server.inspected
            with SessionLocal() as db:
                evidence = list(db.scalars(select(AgentEvidenceRecord).where(AgentEvidenceRecord.run_id == run_id)))
                if case == "compare":
                    assert run["status"] == "completed" and len(server.requests) == 5
                    assert len(evidence) == 1 and evidence[0].artifact_id == server.result_id
                    assert all(value in json.dumps(run["result"]) for value in ("8100", "7600"))
                else:
                    assert run["status"] == "failed" and len(server.requests) == 3 and not evidence
            assert file_hash(projection) == receipt["projection_sha256"]
            print(case, run["status"], "requests", len(server.requests), "evidence", len(evidence), flush=True)
        print("PASS: 8100/7600 cents from a fresh query; metadata alone refused; same file in another project has no guide.")


if __name__ == "__main__":
    with TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), smoke.Fixture) as server:
        with patch.object(smoke, "catalog_call", decide):
            Thread(target=server.serve_forever, daemon=True).start()
            try:
                verify(Path(tmp) / "demo", server)
            finally:
                server.shutdown()
