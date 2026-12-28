"""Exercise an order/line fanout, a false aggregate and a corrected calculation."""
from pathlib import Path
import json
import os
import secrets
import subprocess
import sys

from verification.tests.bench.test_dataset_compute import API, OPS, _create


def prepare(folder, client, header):
    from verification.bench.capabilities.dbfox_data.commerce.runtime import Console
    console = Console(client, header)
    owner = console.json("POST", API + "/conversations", json={"project_id": console.project})["session"]["id"]
    scope = {"project_id": console.project, "session_id": owner}
    nodes = []

    def add(name, kind, parents, code, **options):
        nodes.append(dict(id=name, kind=kind, inputs=parents, code=code, x=len(nodes)*220, y=0, **options))

    for name, ddl, rows in (
        ("orders", "shop TEXT, oid TEXT, paid INTEGER, PRIMARY KEY(shop, oid)", [("A", "01", 30), ("B", "01", 40)]),
        ("lines", "shop TEXT, oid TEXT, price INTEGER", [("A", "01", 10), ("A", "01", 20), ("B", "01", 40)]),
    ):
        file = folder / (name + ".db")
        _create(file, "CREATE TABLE items(" + ddl + ")", rows)
        source = console.bind_existing(file, {"items"})
        add(name, "source", [], ("SELECT shop, oid, paid FROM items" if name == "orders" else "SELECT shop, oid, price FROM items"), database_id=source.database_id, resource_version=source.version)
    add("links", "profile", ["orders", "lines"], "", keys=[["shop", "shop"], ["oid", "oid"]])
    add("totals", "sql", ["orders", "lines"],
        "SELECT o.shop, sum(o.paid) AS revenue, sum(l.price) AS expected FROM orders o "
        "JOIN lines l USING (shop, oid) GROUP BY o.shop")
    add("audit", "check", ["totals"], "SELECT shop, revenue, expected FROM totals WHERE abs(revenue-expected) > $tolerance")
    return scope, dict(version=1, flow="orders", nodes=nodes, params={"tolerance": 0})


def verify(folder):
    from fastapi.testclient import TestClient
    os.environ.update(DBFOX_PRODUCT_RUNTIME="1", DBFOX_ENGINE_TOKEN=secrets.token_urlsafe(32),
                      DBFOX_RUNTIME_DIR=str(folder), DBFOX_DATABASE_URL="sqlite:///" + (folder/"meta.db").as_posix())
    from engine.main import app, LOCAL_SECURE_TOKEN
    headers = {"X-Local-Token": LOCAL_SECURE_TOKEN}
    with TestClient(app) as client:
        scope, flow = prepare(folder, client, headers)

        def op(name, data, status=200):
            r = client.post(OPS + "flows." + name, headers=headers, params=scope, json=data)
            assert r.status_code == status, (name, r.status_code, r.text[:500])
            return r.json()

        first = op("run", dict(definition=flow))
        candidates = op("links", {"sources": flow["nodes"][:2]})["candidates"]
        assert candidates[0]["columns"] == [["shop", "shop"], ["oid", "oid"]], candidates
        result = first["results"]
        assert result[-1]["error"] == "FLOW_VIOLATIONS"
        preview = op("preview", result[-1]["output"])
        assert preview["rows"] == [["A", "60", "30"]], preview
        p = op("preview", result[2]["output"])
        profile = dict(zip([col[0] for col in p["columns"]], p["rows"][0], strict=True))
        assert profile["left_amplified_rows"] == "1" and profile["inner_rows"] == "3"
        flow["nodes"][3]["code"] = ("SELECT o.shop, sum(o.paid) AS revenue, sum(l.subtotal) AS expected "
                                   "FROM orders o JOIN (SELECT shop, oid, sum(price) AS subtotal FROM lines "
                                   "GROUP BY shop, oid) l USING (shop, oid) GROUP BY o.shop")
        rerun = op("run", dict(definition=flow, target="audit", resume=first["id"]))
        assert [r["status"] for r in rerun["results"]] == ["cached", "cached", "success", "success"], rerun
        assert rerun["results"][-1]["rows"] == 0
        assert op("history", dict(flow="orders"))["runs"][0] == rerun
        # A Python result is only reusable for its exact inputs and code.
        from dlcs.dbfox_data.backend.python_exchange_wire import canonical_json, digest
        source = result[0]["output"]
        code = "out = orders.groupby('shop').paid.sum()"
        def exchange(name, body):
            r = client.post(OPS+"datasets.python."+name, headers=headers, params=scope, json=body)
            assert r.is_success, r.text[:240]
            return r.json()
        ticket = json.loads(exchange("prepare", {"mode": "manual", "program": code,
                            "inputs": [{"alias": "orders", **source}]})["document"])
        table = {"columns": [{"name": "shop", "type": "VARCHAR"}, {"name": "paid", "type": "BIGINT"}],
                 "rows": [["A", "30"], ["B", "40"]]}
        document = canonical_json({"format": "dbfox.python.output.v1", "table": table, "table_sha256": digest(table),
                                   **{k: ticket[k] for k in ("exchange_id", "program_sha256", "packet_sha256")}})
        imported = exchange("import", dict(exchange_id=ticket["exchange_id"], document=document,
                                          accepts_unverified_execution=True))
        flow["nodes"].append(dict(id="external", inputs=["orders"], code=code, kind="python", x=1, y=1,
                                  database_id=imported["database_id"], resource_version=imported["resource_version"]))
        python = dict(definition=flow, target="external", resume=first["id"])
        assert op("run", python)["results"][-1]["status"] == "success"
        flow["nodes"][-1]["code"] += " # changed"
        assert op("run", python)["results"][-1]["error"] == "FLOW_PYTHON_CHANGED"
        # A failed check stops dependents, not independent branches.
        flow["nodes"].append(dict(id="decision", inputs=["audit"], kind="sql",
                                  code="SELECT count(*) AS n FROM audit", x=2, y=2))
        flow["nodes"][4]["code"] = "SELECT shop FROM totals WHERE revenue > 0"
        blocked = op("run", dict(definition=flow, target="decision", resume=rerun["id"]))
        assert blocked["results"][-1]["status"] == "blocked"
        flow["nodes"][0]["inputs"] = ["audit"]
        op("run", dict(definition=flow), 400)


def test_analysis_flow(tmp_path):
    subprocess.run([sys.executable, "-m", "verification.tests.bench.test_analysis_flow", str(tmp_path)], check=True)


if __name__ == "__main__":
    verify(Path(sys.argv[1]))
