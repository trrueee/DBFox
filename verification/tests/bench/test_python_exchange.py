"""Actual app operations plus only trusted synthetic outside computation."""
from decimal import Decimal, localcontext
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys

import pytest

from verification.tests.bench.test_dataset_compute import API, OPS, _ref

SELF = "verification.tests.bench.test_python_exchange"


def _probe(folder):
    from fastapi.testclient import TestClient
    from verification.bench.capabilities.dbfox_data.commerce.runtime import Console
    from dlcs.dbfox_data.backend.python_exchange_wire import canonical_json, digest

    for key in ("DBFOX_ALLOW_GUARDRAIL_BYPASS", "DBFOX_BYPASS_CONFIRMATION", "DBFOX_TESTING",
                "DBFOX_SYSTEM_DLC_DIR", "DBFOX_SYSTEM_DLC_MANIFEST", "DBFOX_PI_CHAT"):
        os.environ.pop(key, None)
    os.environ.update(DBFOX_PRODUCT_RUNTIME="1", DBFOX_ENGINE_TOKEN=secrets.token_urlsafe(32),
                      DBFOX_RUNTIME_DIR=str(folder), DBFOX_DATABASE_URL="sqlite:///" + (folder / "meta.db").as_posix())
    from engine.main import app, LOCAL_SECURE_TOKEN
    headers = {"X-Local-Token": LOCAL_SECURE_TOKEN}
    with TestClient(app) as client:
        console = Console(client, headers)
        owner, other = [console.json("POST", API + "/conversations", json={"project_id": console.project})["session"]["id"]
                        for _ in range(2)]
        scope = {"project_id": console.project, "session_id": owner}

        def op(name, data, status=200, params=scope):
            r = client.post(OPS + name, headers=headers, params=params, json=data)
            assert r.status_code == status, (name, r.status_code, r.text[:500])
            return r.json()

        names = ("orders", "rates")
        sources = [console.bind_existing(folder / f"{name}.db", {"input"}) for name in names]
        refs = []
        for alias, source, column in zip(names, sources, ("amount", "multiplier"), strict=True):
            capture = op("datasets.capture", {"database_id": source.database_id,
                "resource_version": source.version, "sql": f"SELECT sku, {column} FROM input ORDER BY sku"})
            refs.append({"alias": alias, **_ref(capture)})
        request = {"mode": "manual", "inputs": refs, "program": "raise RuntimeError('must not execute packet source')"}
        export = op("datasets.python.prepare", request)
        ticket = {"exchange_id": export["exchange_id"]}
        assert op("datasets.python.cancel", ticket)["status"] == "cancelled"
        op("datasets.python.import", {**ticket, "document": "{}", "accepts_unverified_execution": True}, 409)
        export = op("datasets.python.prepare", request)
        packet = json.loads(export["document"])
        assert export["dbfox_executes_code"] is False
        assert packet["inputs"][0]["table"]["rows"][0] == ["0007", "12345678901234567890123456789.12345678"]
        ticket = {"exchange_id": packet["exchange_id"]}
        id_fields = ("exchange_id", "packet_sha256", "program_sha256")
        expected = "24691357802469135780246913578.24691356"
        columns = [{"name": "sku", "type": "VARCHAR"}, {"name": "weighted", "type": "DECIMAL(38,8)"}]
        try:
            import pandas
        except ImportError:
            pandas = None
        if pandas:
            from tools.python_exchange_client import open_packet, pack_output
            checked, inputs = open_packet(export["document"])
            merged = inputs["orders"].merge(inputs["rates"], on="sku", validate="one_to_one")
            with localcontext() as context:
                context.prec = 40
                merged["weighted"] = merged["amount"].map(Decimal) * merged["multiplier"]
            output = json.loads(pack_output(checked, merged[["sku", "weighted"]], columns))
            print("Pandas output packet verified with real typed merge")
        else:
            table = {"columns": columns, "rows": [["0007", expected], ["7", "2.00000000"]]}
            output = {"format": "dbfox.python.output.v1", **{key: packet[key] for key in id_fields},
                      "table_sha256": digest(table), "table": table}
        base = {**ticket, "accepts_unverified_execution": True}
        op("datasets.python.import", {**ticket, "document": canonical_json(output)}, 422)
        op("datasets.python.prepare", {**request, "mode": "automatic"}, 422)
        op("datasets.python.import", {**base, "document": canonical_json(output)}, 404, {**scope, "session_id": other})
        op("datasets.python.import", {**base, "document": canonical_json({**output, "packet_sha256": "0" * 64})}, 409)
        malformed = {"columns": columns, "rows": [["7", "0.111111111"]]}
        op("datasets.python.import", {**base, "document": canonical_json({
            **output, "table": malformed, "table_sha256": digest(malformed),
        })}, 409)
        assert op("datasets.python.status", ticket)["status"] == "waiting"
        published = op("datasets.python.import", {**base, "document": canonical_json(output)})
        assert published["source"]["verification"] == "operator_submitted_unverified"
        assert len(published["source"]["inputs"]) == 2 and published["row_count"] == 2
        assert op("datasets.python.status", ticket)["status"] == "imported"
        op("datasets.python.import", {**base, "document": canonical_json(output)}, 409)
        info = op("datasets.describe", _ref(published))
        assert info["python_execution"] == "operator_submitted_unverified" and len(info["input_versions"]) == 2
        queried = console.operation("console.execute", session_id=owner, database_id=published["database_id"],
                                    sql="SELECT sku, weighted FROM main.data ORDER BY sku")
        assert queried["rows"] == [{"sku": "0007", "weighted": expected}, {"sku": "7", "weighted": "2.00000000"}], queried
        next_ticket = json.loads(op("datasets.python.prepare", request)["document"])
        assert console.operation("databases.delete", database_id=sources[1].database_id)["deleted"]
        op("datasets.describe", _ref(published), 409)
        op("datasets.python.import", {**base, "exchange_id": next_ticket["exchange_id"],
                                      "document": canonical_json({**output, **{key: next_ticket[key] for key in id_fields}})}, 409)
        print("Real DBFox HTTP round-trip, cancellation, one-time publish, type fidelity and second-parent revocation passed.")


def test_actual_app_exchange(tmp_path):
    def create(path, ddl, rows):
        with sqlite3.connect(path) as db:
            db.execute(ddl)
            db.executemany("INSERT INTO input VALUES (?,?)", rows)
    create(tmp_path / "orders.db", "CREATE TABLE input(sku TEXT, amount TEXT)",
           [("0007", "12345678901234567890123456789.12345678"), ("7", "1")])
    create(tmp_path / "rates.db", "CREATE TABLE input(sku TEXT, multiplier INTEGER)", [("0007", 2), ("7", 2)])
    result = subprocess.run([sys.executable, "-m", SELF, str(tmp_path)], cwd=Path(__file__).resolve().parents[3],
                            timeout=240, capture_output=True, text=True, encoding="utf-8")
    print(result.stdout)
    assert result.returncode == 0, result.stderr[-6000:]


def test_wire_fails_closed():
    from dlcs.dbfox_data.backend.python_exchange_wire import decode, strict_json, unpack_table
    assert decode("9007199254740993", "BIGINT") == 9007199254740993
    assert decode("0.100", "DECIMAL(4,3)") == Decimal("0.100")
    for value, dtype in (("0.10001", "DECIMAL(4,3)"), (9007199254740993, "BIGINT"), ("nan", "DOUBLE")):
        with pytest.raises(ValueError):
            decode(value, dtype)
    with pytest.raises(ValueError):
        strict_json('{"x":1,"x":2}')
    with pytest.raises(ValueError):
        unpack_table({"columns": [{"name": "x", "type": "VARCHAR"}], "rows": [["value"]] * 20_001})


if __name__ == "__main__":
    _probe(Path(sys.argv[1]))
