"""Local SDK + authenticated project operations, scripted turns, two synthetic schemas.

Run with python -m verification.testkit.pi_knowledge_smoke in a fresh process.
This is not model evaluation, native Pi skill loading or a built-in business recipe.
"""
from contextlib import closing
from hashlib import sha256
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
from secrets import token_hex
import sqlite3
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import select

from verification.bench.capabilities.dbfox_data.commerce.runtime import Console, DATA
from verification.testkit import pi_chat_smoke as smoke


SAMPLES = {
    "receipts": (
        """CREATE TABLE receipts(receipt TEXT PRIMARY KEY, cents INT, after_fee INT, state TEXT);
           INSERT INTO receipts VALUES ('01',1500,1400,'posted'),('02',3000,2800,'posted'),('03',9000,0,'void');""",
        ["receipt"], {"amount": "cents", "status": "state", "id": "receipt"}, "一张收据", "after_fee",
    ),
    "moves": (
        """CREATE TABLE bills(site TEXT, ticket INT, PRIMARY KEY(site,ticket));
           INSERT INTO bills VALUES ('a',7),('b',7);
           CREATE TABLE moves(store TEXT, n INT, batch INT, gross INT, net INT, result TEXT,
             PRIMARY KEY(store,n,batch), FOREIGN KEY(store,n) REFERENCES bills(site,ticket));
           INSERT INTO moves VALUES ('a',7,1,1000,950,'posted'),('a',7,2,500,450,'posted'),
             ('b',7,1,3000,2800,'posted'),('b',7,2,9000,0,'void');""",
        ["store", "n", "batch"], {"amount": "gross", "status": "result", "site": "store",
                                  "ticket": "n", "capture": "batch"}, "每店每票每笔分次到账", "net",
    ),
}


def script(server, names, replies):
    if not replies:
        # No table, project instructions or method body in the initial request.
        assert server.definition["source_id"] not in json.dumps(server.requests[-1])
        return names["schema_search"], {"queries": ["门店到账额"]}
    hits = replies[0]["facts"]["candidates"]
    if server.expected is None:
        assert not hits
        server.checked = True
        return "submit_answer", {"parts": [{"text": "不可见。", "citations": []}]}
    assert len(hits) == 1 and "confirmed_alias_hint" in hits[0]["reasons"]
    if len(replies) == 1:
        return names["schema_inspect"], {"targets": [hits[0]["table_name"]], "method": server.method}
    facts = replies[1]["facts"]
    assert facts["method"]["name"] == server.method and facts["method"]["body"]
    assert "published_guide" not in facts
    item, = facts["catalog_knowledge"]["items"]
    spec = item["definition"]
    assert spec["fields"] == server.definition["fields"] and spec["source_id"] == server.definition["source_id"]
    if len(replies) == 2:
        fields = spec["fields"]
        # The fixture supplies all identifiers and the filter; no production data.
        return names["sql_validate"], {"sql": (
            f"""SELECT SUM("{fields['amount']}") AS total FROM "{item['table']}" """
            f"""WHERE "{fields['status']}"='posted'""")}
    if len(replies) == 3:
        return names["sql_execute_readonly"], {"validation_artifact_id": replies[2]["facts"]["validation_artifact_id"]}
    result = replies[3]["facts"]
    assert len(replies) == 4 and result["rows"] == [{"total": str(server.expected)}], result["rows"]
    server.checked, server.artifact = True, result["artifact_id"]
    return "submit_answer", {"parts": [{"text": f"共 {server.expected} 分。", "citations": [server.artifact]}]}


def run(root, server):
    for name in ("DBFOX_TESTING", "DBFOX_BYPASS_CONFIRMATION", "DBFOX_ALLOW_GUARDRAIL_BYPASS",
                 "DBFOX_SYSTEM_DLC_DIR", "DBFOX_SYSTEM_DLC_MANIFEST"):
        os.environ.pop(name, None)
    os.environ.update(DBFOX_ENGINE_TOKEN=token_hex(32), DBFOX_RUNTIME_DIR=str(root / "runtime"),
                       DBFOX_PRODUCT_RUNTIME="1", DBFOX_DATABASE_URL="")
    from engine import main
    from engine.db import SessionLocal
    from engine.models import AgentEvidenceRecord
    from engine.pi_host.bridge import PiHarness

    profile = SimpleNamespace(model_name="fixture:local", model_digest="b"*64,
                              context_length=32768, output_token_limit=4096)
    process = SimpleNamespace(configured=True, loaded_context=None, capabilities=None,
                            require_profile=lambda: profile, close=lambda: None,
                              endpoint=lambda: SimpleNamespace(api_base=f"http://127.0.0.1:{server.server_port}/v1"))
    auth = {"X-Local-Token": main.LOCAL_SECURE_TOKEN}
    server.catalog = True
    with patch.object(main, "ManagedLocalModel", lambda *_: process), TestClient(main.app) as client:
        assert isinstance(main.app.state.agent_coordinator.harness, PiHarness)
        c = Console(client, auth)
        assert client.post(f"{DATA}/catalog.methods", params={"project_id": c.project}, json={}).status_code in (401, 403)
        client.headers.update(auth)
        pack = c.operation("catalog.methods")
        assert len(pack["dictionary"]["entities"]) == 11 and len(pack["methods"]) == 5
        for index, (table, (ddl, keys, fields, grain, net)) in enumerate(SAMPLES.items()):
            path = root / (table + ".sqlite")
            with closing(sqlite3.connect(path)) as db, db:
                db.executescript(ddl)
            source = c.bind_existing(path, {table} if not index else {table, "bills"})
            listing = c.operation("catalog.tables", database_id=source.database_id)
            scope = {"database_id": source.database_id, "resource_version": source.version,
                     "catalog_revision": listing["catalog_revision"], "term": "门店到账额",
                     "table_id": next(t["table_id"] for t in listing["tables"] if t["table_name"] == table)}
            server.definition = {"entity": "payment", "keys": keys, "fields": fields, "unit": "分",
                                 "source_id": "spec:pre_fee", "meaning": "扣费前", "grain": grain,
                                 "time_basis": "截至本次登记", "applies_when": "CNY，状态 posted"}
            payload = {**scope, "expected_revision": 0, "action": "propose", "definition": server.definition}
            assert client.post(f"{DATA}/catalog.review", params={"project_id": c.other}, json=payload).status_code == 409
            assert not c.operation("catalog.review", **payload)["active"]
            for case, expected in (("draft", None), ("confirmed", 4500), ("corrected", 4200), ("withdrawn", None)):
                if case == "corrected":
                    server.definition = {**server.definition, "fields": {**fields, "amount": net},
                                         "source_id": "spec:after_fee", "meaning": "扣费后"}
                    c.operation("catalog.review", **scope, action="propose", expected_revision=2,
                                definition=server.definition)
                if expected:
                    c.operation("catalog.review", **scope, action="confirm", share_with_agent=True,
                                expected_revision=1 if case == "confirmed" else 3)
                if case == "withdrawn":
                    c.operation("catalog.review", **scope, action="withdraw", expected_revision=4)
                server.case, server.expected, server.requests, server.checked = case, expected, [], False
                server.method = pack["methods"][index + int(case == "corrected")]["name"]
                url = "/api/v1/conversations"
                response = client.post(url, json={"project_id": c.project, "resource_intents": [
                    {"kind": "dbfox.data.database", "id": source.database_id},
                ]}).raise_for_status()
                route = url + "/" + response.json()["session"]["id"]
                run_id = client.post(route + "/inputs", json={
                    "content": "按当前确认口径，门店到账额是多少分？", "idempotency_key": table + "_" + case,
                    "answer_requirements": {"evidence": "when_observed"}, "delivery_mode": "queue",
                    "workspace_context": {}, "selected_artifact_ids": [],
                }).raise_for_status().json()["run_id"]
                report = smoke.settled(client, route, run_id)
                assert server.checked
                with SessionLocal() as db:
                    evidence = list(db.scalars(select(AgentEvidenceRecord).where(AgentEvidenceRecord.run_id == run_id)))
                    if expected is not None:
                        assert report["status"] == "completed" and len(evidence) == 1
                        assert evidence[0].artifact_id == server.artifact
                    else:
                        assert report["status"] == "failed" and not evidence
                assert sha256(path.read_bytes()).hexdigest() == source.digest
                print(table, case, report["status"], "cents", expected, "evidence", len(evidence), flush=True)
            history = c.operation("catalog.knowledge", **scope)["events"]
            assert [e["revision"] for e in history] == [5, 4, 3, 2, 1] and not any(e["active"] for e in history)
        print("PASS: 2 schemas, 3 requested methods, 4 cited results, 4 expected refusals; no external model.")


if __name__ == "__main__":
    with TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), smoke.Fixture) as http:
        with patch.object(smoke, "catalog_call", script):
            Thread(target=http.serve_forever, daemon=True).start()
            try:
                run(Path(tmp), http)
            finally:
                http.shutdown()
