"""Exercise the real product HTTP surface without any model, tenant or user database."""
from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
from uuid import uuid4


def _probe(root: Path, stage: str) -> None:
    for k in ("DBFOX_ALLOW_GUARDRAIL_BYPASS", "DBFOX_BYPASS_CONFIRMATION", "DBFOX_TESTING",
              "DBFOX_SYSTEM_DLC_DIR", "DBFOX_SYSTEM_DLC_MANIFEST"):
        os.environ.pop(k, None)
    runtime = root / "runtime"
    runtime.mkdir(exist_ok=True)
    os.environ.update(DBFOX_ENGINE_TOKEN=secrets.token_urlsafe(32), DBFOX_PRODUCT_RUNTIME="1",
                      DBFOX_RUNTIME_DIR=str(runtime),
                      DBFOX_DATABASE_URL=f"sqlite:///{(runtime / 'metadata.sqlite').as_posix()}")
    from fastapi.testclient import TestClient
    from engine.main import LOCAL_SECURE_TOKEN, app
    from verification.bench.capabilities.dbfox_data.commerce.runtime import Console

    trace = root / "observations.json"
    data = root / "items.sqlite"
    auth = {"X-Local-Token": LOCAL_SECURE_TOKEN}
    with TestClient(app) as client:
        if stage == "first":
            console = Console(client, auth)
            with closing(sqlite3.connect(data)) as db, db:
                db.execute("CREATE TABLE items(day TEXT, dept TEXT, cents INTEGER, rowkey TEXT, large INTEGER)")
                db.executemany("INSERT INTO items VALUES(?,?,?,?,?)", [
                    (f"2026-10-{i:02d}", "东" if i % 2 else "西", i if i < 22 else None, f"{i:04d}", 9007199254740993)
                    for i in range(1, 23)
                ])
            warehouse = console.bind_existing(data, {"items"})

            def query(sql):
                return console.operation("console.execute", database_id=warehouse.database_id, sql=sql,
                                         execution_id=uuid4().hex)

            src = query("SELECT day,dept,cents,rowkey,large FROM items ORDER BY day")
            other = query("SELECT day FROM items ORDER BY day")
            many = query("SELECT a.day,b.day AS stamp,c.day AS entry FROM items a CROSS JOIN items b CROSS JOIN items c")
            assert src["status"] == other["status"] == many["status"] == "success"
            facts = {"input": {"artifact_id": src["result_artifact_id"], "artifact_version": 1},
                     "params": {"project_id": console.project, "session_id": src["session_id"]},
                     "run": src["run_id"], "db": warehouse.database_id}
        else:
            facts = json.loads(trace.read_text(encoding="utf-8"))
        target, params = facts["input"], facts["params"]

        def post(name="open", body=target, status=200, scope=params):
            path = "/api/v1/dlcs/dbfox.visualization/operations/report." + name
            response = client.post(path, headers=auth, params=scope, json=body)
            assert response.status_code == status, (name, status, response.status_code, response.text[:260])
            if status != 200:
                assert '"catalog"' not in response.text and '"read"' not in response.text
            return response.json()

        if stage == "first":
            start = post()
            assert start["head"] == start["revision"] == 0 and start["run_id"] == facts["run"]
            assert start["read"]["payload"]["row_count"] == 22
            assert start["read"]["payload"]["fields"][4]["values"][0] == "9007199254740993"
            ids = {v["id"] for v in start["catalog"]}
            assert {"s2", "s4", "n0", "bar_0_2", "line_0_2", "rows", "note"} <= ids, ids
            assert "bar_0_4" not in ids and "s3" not in ids
            post(body={**target, "artifact_version": 2}, status=409)
            post(scope={**params, "project_id": console.other}, status=404)
            post(scope={**params, "session_id": other["session_id"]}, status=404)
            post(scope={}, status=400)
            post(body={"artifact_id": many["result_artifact_id"], "artifact_version": 1},
                 scope={**params, "session_id": many["session_id"]}, status=409)
            first = {**target, "binding": start["binding"], "expected_head": 0, "based_on": 0,
                     "command_id": uuid4().hex, "design": {**start["design"], "parts": ["s2", "rows"]}}
            post("save", {**first, "binding": "a"*64}, 409)
            post("save", {**first, "design": {**first["design"], "parts": ["missing"]}}, 409)
            post("save", {**first, "design": {**first["design"], "parts": ["rows"]}}, 409)
            post("save", {**first, "design": {**first["design"], "parts": ["n0", "n0"]}}, 422)
            post("save", {**first, "design": {**first["design"], "records": []}}, 422)
            v1 = post("save", first)
            assert v1["revision"] == 1 and v1["saved_read_id"] == v1["read"]["read_id"]
            assert post("save", first)["revision"] == 1
            post("save", {**first, "command_id": uuid4().hex}, 409)
            second = {**first, "command_id": uuid4().hex, "expected_head": 1, "based_on": 1,
                      "design": {"title": "按部门复核", "columns": 1, "parts": ["bar_0_2", "s2", "note"],
                                 "note": "金额按分", "selection": {"column": 1, "row": 0}}}
            post("save", {**second, "command_id": first["command_id"]}, 409)
            post("save", {**second, "design": {**second["design"], "selection": {"column": 1, "row": 22}}}, 409)
            v2 = post("save", second)
            assert v2["revision"] == v2["head"] == 2
            assert v2["report_id"] == v1["report_id"]
            assert v2["design"] == second["design"]
            # Publication and editing use the existing scoped operation and artifact authority.
            conversation = console.json("POST", "/api/v1/conversations", json={"project_id": console.project})
            snapshot_scope = {**params, "session_id": conversation["session"]["id"]}
            snapshot = client.post("/api/v1/dlcs/dbfox.data/operations/datasets.capture",
                headers=auth, params=snapshot_scope, json={
                    "database_id": warehouse.database_id, "resource_version": warehouse.version,
                    "sql": "SELECT day,dept,cents,rowkey,large FROM items ORDER BY day",
                })
            assert snapshot.status_code == 200, snapshot.text
            assert snapshot.json()["row_count"] == 22
            bt = {"artifact_id": snapshot.json()["snapshot_artifact_id"], "artifact_version": 1}
            initial = post(body=bt, scope=snapshot_scope)
            inside = "1" * 32
            outside = "2" * 32
            east = {"id": inside, "name": "东区", "selection": {"column": 1, "row": 0}, "dimensions": [3, 2]}
            west = {"id": outside, "name": "西区", "selection": {"column": 1, "row": 1}, "dimensions": [2, 0]}
            design = {**initial["design"], "parts": ["s2", "rows"], "selection": east["selection"],
                      "dimensions": [3, 2], "presets": [east, west], "comparison": outside}
            cmd = {**bt, "binding": initial["binding"], "expected_head": 0, "based_on": 0,
                   "command_id": uuid4().hex, "design": design}
            post("save", {**first, "design": design}, status=409)
            post("save", {**cmd, "design": {**design, "dimensions": [3, 3]}}, status=409, scope=snapshot_scope)
            post("save", {**cmd, "design": {**design, "comparison": "3"*32}}, status=422, scope=snapshot_scope)
            post("save", {**cmd, "design": {**design, "presets": [east, {**west, "dimensions": [9]}]}},
                status=409, scope=snapshot_scope)
            stored = post("save", cmd, scope=snapshot_scope)
            assert stored["head"] == stored["revision"] == 1
            assert stored["design"] == design and stored["binding"] == initial["binding"]
            assert stored["filter_groups"][1] == [0, 1] * 11
            assert stored["artifact_id"] == initial["artifact_id"] and stored["read"]["source_fingerprint"] == initial["read"]["source_fingerprint"]
            assert post("save", cmd, scope=snapshot_scope)["revision"] == 1
            edit = {**cmd, "expected_head": 1, "based_on": 1, "command_id": uuid4().hex,
                    "design": {**design, "title": "切换对照", "selection": west["selection"],
                               "dimensions": west["dimensions"], "comparison": inside}}
            newer = post("save", edit, scope=snapshot_scope)
            assert newer["revision"] == 2 and newer["binding"] == stored["binding"]
            assert newer["read"]["source_version"] == stored["read"]["source_version"]
            post(body=bt, scope=params, status=404)
            trace.write_text(json.dumps({**facts, "open": start, "first": v1, "second": v2,
                "snapshot": {"input": bt, "params": snapshot_scope, "initial": initial, "stored": stored, "newer": newer}},
                ensure_ascii=False), encoding="utf-8")
        else:
            after = post()
            assert after["revision"] == 2 and after["design"] == facts["second"]["design"]
            assert after["read"]["read_id"] != after["saved_read_id"] == facts["second"]["saved_read_id"]
            old = post(body={**target, "revision": 1})
            assert old["design"] == facts["first"]["design"] and old["head"] == 2
            restore = {**target, "command_id": uuid4().hex, "based_on": 1, "expected_head": 2,
                       "binding": old["binding"], "design": old["design"]}
            assert post("save", restore)["revision"] == 3
            assert post(body={**target, "revision": 2})["design"] == after["design"]
            with closing(sqlite3.connect(data)) as db, db:
                db.execute("UPDATE items SET cents=123 WHERE rowkey='0021'")
            post(status=409)
            stable = facts["snapshot"]
            persisted = post(body=stable["input"], scope=stable["params"])
            assert persisted["design"] == stable["newer"]["design"]
            assert persisted["binding"] == stable["stored"]["binding"]
            assert persisted["saved_read_id"] == stable["newer"]["saved_read_id"] != persisted["read"]["read_id"]
            original = post(body={**stable["input"], "revision": 1}, scope=stable["params"])
            assert original["design"] == stable["stored"]["design"] and original["head"] == 2
            old_cents = stable["initial"]["read"]["payload"]["fields"][2]["values"][20]
            assert str(old_cents) == "21"
            assert persisted["read"]["payload"]["fields"][2]["values"][20] == old_cents
            post("save", {**restore, "expected_head": 3, "command_id": uuid4().hex}, 409)
            with closing(sqlite3.connect(data)) as db, db:
                db.execute("UPDATE items SET cents=21 WHERE rowkey='0021'")
            assert post()["head"] == 3
            Console(client, auth, projects=(params["project_id"], "unused")).operation(
                "databases.delete", database_id=facts["db"])
            post(status=409)


def test_composed_report_survives_a_fresh_app_instance(tmp_path):
    for stage in ("first", "restart"):
        subprocess.run([sys.executable, "-m", "verification.tests.system.test_composed_view", str(tmp_path), stage],
                       check=True, timeout=150)
    if trace := os.environ.get("DBFOX_SYNTHETIC_REPORT_TRACE"):
        Path(trace).write_bytes((tmp_path / "observations.json").read_bytes())


if __name__ == "__main__":
    _probe(Path(sys.argv[1]), sys.argv[2])
