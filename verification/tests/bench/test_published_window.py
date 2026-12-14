"""Authenticated product round trips for the local publication fixture.

The parent creates only synthetic temporary projects. Each child starts the real
app with a new local token and an existing metadata file, never a network port.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stdout
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
from uuid import uuid4

from engineering.local_job import digest
from verification.bench.capabilities.dbfox_data.commerce.job.fixture import create, jobs

ROOT = Path(__file__).resolve().parents[3]
JOB = "verification.bench.capabilities.dbfox_data.commerce.job"
SELF = "verification.tests.bench.test_published_window"
API = "/api/v1"
OP = "published.window"


def _probe(target: Path, mode: str) -> dict:
    receipt = json.loads((target / "receipt.json").read_text(encoding="utf-8"))
    runtime = target / "runtime"
    meta = runtime / "metadata.sqlite"
    assert target.name == "readback_" + receipt["job_id"] and meta.is_file()
    assert target.resolve() == target and meta.resolve() == meta and "engine.db" not in sys.modules
    for key in ("DBFOX_ALLOW_GUARDRAIL_BYPASS", "DBFOX_BYPASS_CONFIRMATION", "DBFOX_TESTING",
                "DBFOX_SYSTEM_DLC_DIR", "DBFOX_SYSTEM_DLC_MANIFEST"):
        os.environ.pop(key, None)
    os.environ.update(DBFOX_ENGINE_TOKEN=secrets.token_urlsafe(32), DBFOX_PRODUCT_RUNTIME="1",
                      DBFOX_RUNTIME_DIR=str(runtime), DBFOX_DATABASE_URL=f"sqlite:///{meta.as_posix()}")
    from fastapi.testclient import TestClient
    from engine.main import LOCAL_SECURE_TOKEN, app

    table = receipt["tables"]["mart_day"]
    stock = receipt["tables"]["mart_stock"]
    aid = table["artifact_ids"][2]
    scope = {"project_id": receipt["dbfox_project"], "session_id": table["session"]}
    header = {"X-Local-Token": LOCAL_SECURE_TOKEN}
    write_path = f"{API}/dlcs/dbfox.data/operations/published.save"
    result = f"{API}/artifacts/{aid}/representations"
    read_path = result + "/dbfox.dataframe.v1/read"
    query = {"operation": OP, "parameters": {}}
    with TestClient(app) as client:
        def save(body, params=scope):
            return client.post(write_path, headers=header, params=params, json=body)

        def read():
            return client.post(read_path, headers=header, params=scope, json=query)

        if mode == "corrupt":
            desc = client.get(result, params=scope, headers=header).json()
            names = [op["name"] for d in desc for op in d["operations"]]
            assert OP not in names and "page" in names
            assert read().status_code in (404, 409, 422)
            assert save(json.loads(sys.stdin.read())).status_code == 409
            return {"advertised": False, "write": 409}
        first = read()
        if mode == "changed":
            assert first.status_code == 409
            assert "fields" not in first.text and str(target.parent) not in first.text
            request = json.loads(sys.stdin.read())
            assert save(request).status_code == 409
            return {"read": first.status_code, "save": 409}
        assert first.status_code == 200, first.status_code
        item = first.json()
        payload = item["payload"]
        binding = payload["binding"]
        assert item["operation"] == OP and item["consistency"] == "live_reexecution"
        assert item["source_version"] == table["resource_ref"]["version"] == binding["resource_version"]
        assert item["source_fingerprint"] == table["query_fingerprint"] == binding["query_fingerprint"]
        assert payload["binding_sha256"] == digest(binding)
        assert (binding["artifact_id"], binding["session_id"], binding["run_id"]) == (aid, table["session"], table["run"])
        assert binding["projection_sha256"] == receipt["projection_sha256"]
        assert binding["job_id"] == receipt["job_id"]
        assert binding["database_id"] == receipt["database_id"]
        assert binding["project_id"] == receipt["dbfox_project"]
        assert binding["sql_artifact_id"] == table["artifact_ids"][1]
        assert payload["row_count"] == 7 and not payload["has_next_page"] and not payload["source_truncated"]
        fields = {field["name"]: field["values"] for field in payload["fields"]}
        expected_rows = [dict(zip(fields.keys(), values, strict=True))
                         for values in zip(*fields.values(), strict=True)]
        assert expected_rows == table["rows"] and digest(expected_rows) == binding["rows_sha256"]
        state = {k: payload[k] for k in ("artifact_id", "binding_sha256", "revision", "selection")}
        if mode == "read":
            return {"state": state, "result": item}

        base = f"{API}/projects"
        artifact = client.get(f"{base}/{scope['project_id']}/artifacts/{aid}", headers=header).json()
        assert artifact["resource_refs"] == [table["resource_ref"]]
        assert client.get(f"{base}/{receipt['other_project']}/artifacts/{aid}", headers=header).status_code == 404
        descriptor = client.get(result, params=scope, headers=header).json()
        assert any(op["name"] == OP and op["result_kind"] == "json" for d in descriptor for op in d["operations"])
        assert client.post(read_path, params=scope, json=query).status_code == 401
        assert client.post(read_path, headers=header, params={"session_id": stock["session"]},
                           json=query).status_code == 404
        assert client.post(read_path, headers=header, params=scope,
                           json={**query, "parameters": {"page": 2}}).status_code == 422

        # Identical command, database, result shape and row values: not enrolled.
        from verification.bench.capabilities.dbfox_data.commerce.job.readback import QUERIES
        other = client.post(f"{API}/dlcs/dbfox.data/operations/console.execute", headers=header,
                            params={"project_id": scope["project_id"]},
                            json={"database_id": receipt["database_id"], "sql": QUERIES["mart_day"],
                                  "question": "same shape", "execution_id": uuid4().hex}).json()
        assert other["rows"] == expected_rows and other["result_artifact_id"] != aid
        for other_id, session in [(stock["artifact_ids"][2], stock["session"]),
                                  (other["result_artifact_id"], other["session_id"])]:
            foreign = f"{API}/artifacts/{other_id}/representations"
            other_scope = {"session_id": session}
            operations = client.get(foreign, params=other_scope, headers=header).json()
            assert OP not in {op["name"] for d in operations for op in d["operations"]}
            assert client.post(foreign + "/dbfox.dataframe.v1/read", headers=header,
                               params=other_scope, json=query).status_code in (404, 409, 422)

        assert payload["revision"] == 0
        choice = {"start": "2026-10-01", "end": "2026-10-02", "measure": "cash_net_cent"}
        request = {**state, "selection": choice}
        assert client.post(write_path, params=scope, json=request).status_code == 401
        assert save(request, {**scope, "project_id": receipt["other_project"]}).status_code in (403, 404, 409)
        assert save(request, {**scope, "session_id": stock["session"]}).status_code == 404
        invalid = []
        for update in ({"binding_sha256": "0" * 64}, {"revision": 2}, {"revision": False}, {"sql": "SELECT 1"},
                       {"selection": {**choice, "measure": "orders_paid"}},
                       {"selection": {**choice, "measure": "sum(paid_cent)"}},
                       {"selection": {**choice, "start": "2026-09-30"}},
                       {"selection": {**choice, "start": "2026-10-04"}},
                       {"selection": {**choice, "end": "2026-10-08"}},
                       {"selection": {**choice, "end": "2026-02-29"}}):
            resp = save({**request, **update})
            assert resp.status_code in (400, 409, 422), (update, resp.status_code)
            invalid.append(resp.status_code)
        assert read().json()["payload"]["revision"] == 0
        with ThreadPoolExecutor(max_workers=2) as pool:
            batch = list(pool.map(save, [request, request]))
        assert sorted(r.status_code for r in batch) == [200, 409]
        written = next(r.json() for r in batch if r.status_code == 200)
        assert written == {**request, "revision": 1}
        assert save(request).status_code == 409
        assert read().json()["payload"]["selection"] == choice
        return {
            "artifact": {k: artifact[k] for k in ("id", "version", "type", "schema_version", "status",
                                                 "session_id", "resource_refs", "title", "payload")},
            "descriptor": descriptor, "result": item, "request": request, "saved": written,
            "race": [200, 409], "invalid": invalid,
        }


def _call(module, *args, stdin=None):
    child = subprocess.run([sys.executable, "-m", module, *map(str, args)], cwd=ROOT, text=True,
                           input=stdin, capture_output=True, encoding="utf-8", timeout=90)
    assert child.returncode == 0, child.stderr[-1800:] + child.stdout[-500:]
    return json.loads(child.stdout)


def _publish(folder, variant):
    job = jobs(folder, variant, publish=True)
    result = job.run(digest(job.plan))
    assert result["state"] == "succeeded"
    _call(JOB, "readback", folder, "--job-id", job.job_id)
    return folder / ("readback_" + job.job_id), result


def test_approved_artifact_save_cas_restart_and_version_isolation(tmp_path):
    folder = tmp_path / "synthetic"
    create(folder)
    base, one = _publish(folder, "base")
    initial = _call(SELF, base, "save")
    first = initial["result"]["payload"]
    assert first["binding"]["inputs"] == one["plan"]["inputs"]
    assert first["binding"]["model_sha256"] == one["plan"]["model_sha256"]
    # New process: full lifespan and product authorization, not just a store lookup.
    reopened = _call(SELF, base, "read")
    assert reopened["state"] == initial["saved"]
    assert reopened["result"]["read_id"] != initial["result"]["read_id"]
    assert reopened["result"]["payload"]["fields"] == first["fields"]
    state = base / "runtime" / "dlcs" / "data" / "dbfox.data" / "state.sqlite3"
    with closing(sqlite3.connect(state.as_uri() + "?mode=ro", uri=True)) as db:
        settings = db.execute("SELECT revision,selection FROM published_window_settings").fetchall()
        assert len(settings) == 1 and settings[0][0] == 1 and json.loads(settings[0][1]) == initial["saved"]["selection"]
    corrected, two = _publish(folder, "corrected")
    new = _call(SELF, corrected, "read")
    second = new["result"]["payload"]
    assert second["revision"] == 0 and second["binding"]["inputs"] == two["plan"]["inputs"]
    for k in ("inputs", "project_id", "database_id", "artifact_id", "job_id", "projection_sha256", "rows_sha256"):
        assert second["binding"][k] != first["binding"][k]
    new_values = {field["name"]: field["values"] for field in second["fields"]}
    assert sum(map(int, new_values["cash_net_cent"])) == 7690 and new_values["cash_net_cent"][4] == "-10"
    assert sum(map(int, new_values["cohort_net_cent"])) == 8190
    # The old publication must still point to the original data and saved state.
    _call(JOB, "readback", folder, "--job-id", one["job_id"])
    historical = _call(SELF, base, "read")
    assert historical["state"] == initial["saved"]
    assert historical["result"]["payload"]["fields"] == first["fields"]
    old_values = {field["name"]: field["values"] for field in first["fields"]}
    assert sum(map(int, old_values["cash_net_cent"][:2])) == 3700
    assert sum(map(int, old_values["cohort_net_cent"])) == 8100
    # Same path, same schema and resource generation; a different byte version
    # must fail even if the registered day rows happen to be unchanged.
    projection = folder / one["version_dir"] / "projection.sqlite"
    original = projection.read_bytes()
    try:
        with closing(sqlite3.connect(projection)) as db, db:
            db.execute("UPDATE mart_stock SET units=units+1 WHERE sku='0007'")
        changed = _call(SELF, base, "changed", stdin=json.dumps(initial["saved"]))
        assert changed == {"read": 409, "save": 409}
    finally:
        projection.write_bytes(original)
    proof = state.parent / "published-windows-v1" / (initial["artifact"]["id"] + ".json")
    original_proof = proof.read_bytes()
    try:
        damaged = json.loads(original_proof)
        damaged["binding"]["inputs"]["orders"] = "a" * 64
        proof.write_text(json.dumps(damaged), encoding="utf-8")
        assert _call(SELF, base, "corrupt", stdin=json.dumps(initial["saved"])) == {"advertised": False, "write": 409}
    finally:
        proof.write_bytes(original_proof)
    assert _call(SELF, base, "read")["state"] == initial["saved"]
    if os.environ.get("DBFOX_EXPORT_SYNTHETIC_WINDOW"):
        evidence = {"initial": initial, "reopen": reopened, "corrected": new, "changed": changed}
        raw = json.dumps(evidence, ensure_ascii=False, indent=2)
        assert str(tmp_path) not in raw and "X-Local-Token" not in raw
        Path(os.environ["DBFOX_EXPORT_SYNTHETIC_WINDOW"]).write_text(raw, encoding="utf-8")


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        reply = _probe(Path(sys.argv[1]), sys.argv[2])
    print(json.dumps(reply, ensure_ascii=False))
