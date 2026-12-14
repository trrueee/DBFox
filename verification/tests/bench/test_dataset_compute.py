"""Local HTTP integration through real DLC actions, two databases, and a new process."""
from __future__ import annotations

from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys

API = "/api/v1"
OPS = API + "/dlcs/dbfox.data/operations/"
SELF = "verification.tests.bench.test_dataset_compute"
PROGRAMS = [
    """WITH totals AS (
      SELECT sku, SUM(CAST(amount AS DECIMAL(38,8))) AS gross, SUM(units) AS demand
      FROM sales GROUP BY sku
    )
    SELECT t.sku, t.gross, t.demand - s.available AS shortage
    FROM totals t LEFT JOIN stock s ON t.sku=s.sku ORDER BY t.sku""",
    """SELECT s.region, COUNT(DISTINCT t.sku) AS skus, COUNT(*) AS lines
    FROM stock s JOIN sales t ON s.sku=t.sku GROUP BY s.region ORDER BY s.region""",
]
EXPECTED = [
    [{"sku": "0007", "gross": "123456789012345678901234567890.12345677", "shortage": "2"},
     {"sku": "0999", "gross": "0E-8", "shortage": None},
     {"sku": "7", "gross": "10.00000000", "shortage": "1"}],
    [{"region": "east", "skus": "1", "lines": "22"}, {"region": "west", "skus": "1", "lines": "1"}],
]


def _create(path, ddl, rows):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(ddl)
        db.executemany("INSERT INTO items VALUES (?,?,?)", rows)


def _ref(obj):
    return {k: obj[k] for k in ("database_id", "resource_version")}


def _probe(folder, phase):
    from fastapi.testclient import TestClient
    from verification.bench.capabilities.dbfox_data.commerce.runtime import Console

    root = folder / "runtime"
    root.mkdir(exist_ok=True)
    for key in ("DBFOX_ALLOW_GUARDRAIL_BYPASS", "DBFOX_BYPASS_CONFIRMATION", "DBFOX_TESTING",
                "DBFOX_SYSTEM_DLC_DIR", "DBFOX_SYSTEM_DLC_MANIFEST", "DBFOX_PI_CHAT"):
        os.environ.pop(key, None)
    os.environ.update(DBFOX_PRODUCT_RUNTIME="1", DBFOX_ENGINE_TOKEN=secrets.token_urlsafe(32),
                      DBFOX_RUNTIME_DIR=str(root), DBFOX_DATABASE_URL="sqlite:///" + (root / "meta.db").as_posix())
    assert "engine.db" not in sys.modules
    from engine.main import app, LOCAL_SECURE_TOKEN

    header = {"X-Local-Token": LOCAL_SECURE_TOKEN}
    path = folder / "receipt.json"
    old = json.loads(path.read_text()) if phase != "build" else None
    with TestClient(app) as client:
        console = Console(client, header, projects=old["projects"] if old else None)

        def conversation():
            return console.json("POST", API + "/conversations", json={"project_id": console.project})["session"]["id"]

        owner, other = old["sessions"] if old else (conversation(), conversation())
        scope = {"project_id": console.project, "session_id": owner}

        def op(name, data, *, status=200, params=scope):
            r = client.post(OPS + name, headers=header, params=params, json=data)
            assert r.status_code == status, (name, r.status_code, r.text[:750])
            return r.json()

        def read(artifact, session=owner, status=200):
            route = API + f"/artifacts/{artifact}/representations/dbfox.dataframe.v1/read"
            r = client.post(route, headers=header, params={"session_id": session},
                            json={"operation": "page", "parameters": {"page_size": 20}})
            assert r.status_code == status, (r.status_code, r.text[:450])
            if status == 200:
                assert r.json()["consistency"] == "durable_snapshot"
                columns = {x["name"]: x["values"] for x in r.json()["payload"]["fields"]}
                return [dict(zip(columns, row, strict=True)) for row in zip(*columns.values(), strict=True)]

        if phase == "build":
            inputs, captures = [], []
            for alias in ("sales", "stock"):
                source = console.bind_existing(folder / (alias + ".db"), {"items"})
                body = {"database_id": source.database_id, "resource_version": source.version,
                        "sql": ("SELECT sku, amount, units FROM items ORDER BY sku" if alias == "sales" else
                                "SELECT sku, available, region FROM items ORDER BY sku")}
                op("datasets.capture", {**body, "resource_version": "99:99"}, status=409)
                c = op("datasets.capture", body)
                captures.append(c)
                inputs.append(dict(alias=alias, **_ref(c)))
            assert [c["row_count"] for c in captures] == [24, 2]
            catalog = op("datasets.list", {"search": "amount"})
            assert [item["database_id"] for item in catalog["datasets"]] == [captures[0]["database_id"]]
            assert len(catalog["capture_sources"]) == 2
            structure = op("datasets.describe", _ref(captures[0]))
            assert structure["column_count"] == 3 and structure["columns"][0]["name"] == "sku"
            assert structure["sha256"] == captures[0]["sha256"]
            op("datasets.describe", _ref(captures[0]), params={**scope, "session_id": other}, status=409)
            assert op("datasets.list", {}, params={**scope, "session_id": other})["datasets"] == []

            payload = dict(inputs=inputs, language="sql", program=PROGRAMS[0])
            jobs = [op("datasets.compute", {**payload, "program": code}) for code in PROGRAMS]
            for i, job in enumerate(jobs):
                assert job["session_id"] == owner and job["project_id"] == console.project
                assert job["row_count"] == len(EXPECTED[i])
                metadata = job["source"]["computation"]
                assert metadata["program_sha256"] == sha256(PROGRAMS[i].encode()).hexdigest()
                for entry, original in zip(metadata["inputs"], captures, strict=True):
                    assert entry["input_sha256"] == original["sha256"]
                    assert entry["resource"]["version"] == original["resource_version"]
                    assert entry["resource"]["id"] == original["database_id"]
                assert read(job["snapshot_artifact_id"]) == EXPECTED[i], read(job["snapshot_artifact_id"])
            assert jobs[0]["job_id"] != jobs[1]["job_id"]
            assert jobs[0]["database_id"] != jobs[1]["database_id"]
            for invalid in (
                {**payload, "language": "python"},
                {**payload, "inputs": [inputs[0], {**inputs[1], "resource_version": "0" * 64}]},
                {**payload, "inputs": [inputs[0], {**inputs[1], "alias": "sales"}]},
                {**payload, "program": "SELECT sku FROM sales"},
                {**payload, "program": "SELECT sku FROM sales; DELETE FROM stock"},
                {**payload, "program": "SELECT * FROM sales JOIN third USING (sku)"},
                {**payload, "program": "SELECT * FROM sales JOIN read_csv('other.csv') AS stock USING (sku)"},
            ):
                op("datasets.compute", invalid, status=409)
            op("datasets.compute", payload, params={**scope, "session_id": other}, status=409)
            op("datasets.compute", payload, params={**scope, "project_id": console.other}, status=404)
            assert client.post(OPS + "datasets.compute", params=scope, json=payload).status_code == 401
            plan = op("datasets.plans.save", {**_ref(jobs[0]), "title": "库存与采购复核"})
            assert plan["original"]["database_id"] == jobs[0]["database_id"]
            assert op("datasets.plans.list", {}, params={**scope, "session_id": other})["plans"] == []
            path.write_text(json.dumps({"plan": plan, "sessions": [owner, other], "projects": [console.project, console.other],
                                        "jobs": jobs, "inputs": inputs, "stock": source.database_id}), encoding="utf-8")
            print("build: two SQL programs; 24 + 2 inputs; denied stale, scope, unauthenticated and invalid programs")
            return

        for i, job in enumerate(old["jobs"]):
            code = op("datasets.program", _ref(job))
            assert code == {"job_id": job["job_id"], "program": PROGRAMS[i], "source": job["source"]}
            op("datasets.program", _ref(job), params={**scope, "session_id": other}, status=409)
            assert read(job["snapshot_artifact_id"]) == EXPECTED[i], read(job["snapshot_artifact_id"])
            read(job["snapshot_artifact_id"], other, 404)
            out = console.operation("console.execute", session_id=owner, database_id=job["database_id"],
                                    sql="SELECT " + ", ".join(EXPECTED[i][0]) + " FROM main.data ORDER BY 1")
            assert out["status"] == "success" and out["rows"] == EXPECTED[i], out
            assert out["run_id"] != job["run_id"]
            print("reopen:", job["job_id"], out["rows"])

        plan = old["plan"]
        key = {"plan_id": plan["plan_id"]}
        assert op("datasets.plans.list", {})["plans"][0]["plan_id"] == plan["plan_id"]
        op("datasets.plans.open", key, params={**scope, "session_id": other}, status=409)
        op("datasets.plans.rerun", key, status=422)
        assert op("datasets.plans.open", key)["recent_runs"] == []
        rerun = op("datasets.plans.rerun", {**key, "confirm_exact_versions": True})
        assert rerun["outcome"]["captured_values_match"] is True
        assert rerun["receipt"]["database_id"] != plan["original"]["database_id"]
        assert read(rerun["receipt"]["snapshot_artifact_id"]) == EXPECTED[0]
        assert op("datasets.plans.open", key)["plan"] == plan
        assert op("datasets.plans.open", key)["recent_runs"] == [rerun["outcome"]]
        assert read(old["jobs"][0]["snapshot_artifact_id"]) == EXPECTED[0]

        # Losing access to the second parent also blocks plans; no silent rebinding.
        assert console.operation("databases.delete", database_id=old["stock"])["deleted"]
        op("datasets.plans.open", key, status=409)
        op("datasets.plans.rerun", {**key, "confirm_exact_versions": True}, status=409)
        for job in old["jobs"]:
            op("datasets.program", _ref(job), status=409)
        op("datasets.compute", {"inputs": old["inputs"], "language": "sql", "program": PROGRAMS[1]}, status=409)
        print("denied both programs and recomputation after stock grant removal")


def test_two_multisource_programs_reopen_and_requery(tmp_path):
    sales, stock = tmp_path / "sales.db", tmp_path / "stock.db"
    _create(sales, "CREATE TABLE items(sku TEXT, amount TEXT, units INTEGER)",
            [("0007", "0", 0)] * 20 + [("0007", "123456789012345678901234567890.12345678", 8),
                                       ("0007", "-0.00000001", -1), ("7", "10", 1), ("0999", "0", 4)])
    _create(stock, "CREATE TABLE items(sku TEXT, available INTEGER, region TEXT)",
            [("0007", 5, "east"), ("7", 0, "west")])
    before = [sha256(p.read_bytes()).hexdigest() for p in (sales, stock)]
    for phase in ("build", "reopen"):
        result = subprocess.run([sys.executable, "-m", SELF, str(tmp_path), phase],
                                cwd=Path(__file__).resolve().parents[3], timeout=180,
                                capture_output=True, text=True, encoding="utf-8")
        print(result.stdout[-1000:])
        assert result.returncode == 0, result.stderr[-2000:]
        assert before == [sha256(p.read_bytes()).hexdigest() for p in (sales, stock)]
    print("source files unchanged:", *before)


if __name__ == "__main__":
    _probe(Path(sys.argv[1]), sys.argv[2])
