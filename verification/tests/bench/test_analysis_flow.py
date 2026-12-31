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

        from io import BytesIO
        import openpyxl
        import pyarrow as pa
        import pyarrow.parquet as pq

        book = openpyxl.Workbook()
        book.active.append(["sku", "qty"])
        book.active.append(["X", 2])
        xlsx, parquet = BytesIO(), BytesIO()
        book.save(xlsx)
        pq.write_table(pa.table({"sku": ["X"], "qty": [2]}), parquet)
        for suffix, content in [("csv", b"sku,qty\nX,2\nX,3\n"), ("parquet", parquet.getvalue()), ("xlsx", xlsx.getvalue())]:
            upload = client.post(API + "/conversations/" + scope["session_id"] + "/attachments",
                headers={**headers, "X-File-Name": "stock." + suffix, "X-Upload-Key": "inventory-" + suffix,
                         "Content-Type": "application/octet-stream"}, content=content)
            assert upload.is_success, upload.text[:100]
            file = upload.json()
            request = dict(attachment_id=file["id"], source_hash=file["content_sha256"])
            if suffix == "xlsx":
                request.update(sheet="Sheet", header_row=1)
            ref = op("import", request)
            assert op("preview", ref)["total"] == (2 if suffix == "csv" else 1)
            assert op("import", request) == ref
            if suffix == "csv":
                steps = [dict(id="stock", kind="dataset", inputs=[], x=0, y=0, **ref),
                         dict(id="clean", kind="sql", inputs=["stock"], x=1, y=0,
                              code="SELECT sku, CAST(qty AS BIGINT) AS qty FROM stock")]
                result = op("run", dict(definition=dict(version=1, flow="stock", nodes=steps, params={})))
                assert result["results"][-1]["status"] == "success", result
                # The same measurement works on an uploaded inventory file without a catalog.
                steps.append(dict(id="units", kind="sql", inputs=["clean"], x=2, y=0,
                                  code="SELECT sku AS product, sum(qty) AS units FROM clean GROUP BY sku"))
                steps.append(dict(id="lots", kind="sql", inputs=["units", "clean"], x=3, y=0,
                                  code="SELECT u.product AS item, u.units, c.qty FROM units u JOIN clean c ON u.product=c.sku"))
                inventory = op("run", dict(definition=dict(version=1, flow="stock", nodes=steps, params={}),
                                           resume=result["id"]))
                item, = inventory["results"][-1]["grain_checks"]
                assert item["fields"] == ["item"] and item["duplicate_rows"] == 2
            op("import", dict(request, source_hash="0"*64), 404)
        # A projection beyond the preview window must survive SQL composition,
        # caching and re-selection, even when the only violation is at the end.
        many = dict(flow["nodes"][0], code="SELECT a.paid FROM items a CROSS JOIN items b CROSS JOIN items c "
                    "CROSS JOIN items d CROSS JOIN items e CROSS JOIN items f CROSS JOIN items g CROSS JOIN items h "
                    "CROSS JOIN items i CROSS JOIN items j CROSS JOIN items k")
        wide = dict(flow, flow="volume", nodes=[many,
            dict(id="details", kind="sql", inputs=["orders"], code="SELECT paid FROM orders", x=0, y=1),
            dict(id="audit", kind="check", inputs=["details"], code="SELECT count(*) AS n FROM details HAVING count(*) <> 2048", x=0, y=2)])
        volume = op("run", dict(definition=wide))["results"]
        assert [n["rows"] for n in volume] == [2048, 2048, 0], volume
        assert all(n["status"] == "success" and not n["limited"] for n in volume)
        page = op("preview", dict(volume[1]["output"], offset=2040))
        assert page["total"] == 2048 and len(page["rows"]) == 8
        duplicates = op("preview", dict(volume[1]["output"], fields=["paid"], subset="duplicate"))
        assert duplicates["matched"] == 2048 and duplicates["stats"]["distinct"] == 2
        assert duplicates["stats"]["quartiles"] == ["30", "30", "30", "40", "40"]
        ranked = dict(volume[1]["output"], fields=["paid"], subset="duplicate", sort_by="paid", descending=True)
        assert op("preview", dict(ranked, offset=1022))["rows"] == [["40"]] * 2 + [["30"]] * 23
        op("preview", dict(ranked, sort_by="paid DESC"), 409)
        event = dict(flow["nodes"][0], code="SELECT oid, DATE('2026-01-' || oid || ' 09:15:00') AS bucket FROM items")
        clock = dict(id="events", kind="sql", inputs=["orders"], code="SELECT oid, bucket FROM orders", x=1, y=0)
        traced = op("run", dict(definition=dict(flow, flow="time", nodes=[event, clock])))["results"]
        assert traced[-1]["time_grain"] == ["orders.bucket · DAY ← oid"], traced
        first = op("run", dict(definition=flow))
        assert first["results"][0]["grain_checks"][0]["distinct"] == 2, first["results"][0]
        candidates = op("links", {"sources": flow["nodes"][:2]})["candidates"]
        assert candidates[0]["columns"] == [["shop", "shop"], ["oid", "oid"]], candidates
        join = dict(id="joined", kind="sql", inputs=["orders", "lines"], x=1, y=1,
                    code="SELECT o.shop, o.oid AS receipt, l.price FROM orders o JOIN lines l USING (shop, oid)")
        joined = op("run", dict(definition=dict(flow, flow="copies", nodes=[*flow["nodes"][:2], join])))["results"][-1]
        fact, = joined["grain_checks"]
        assert fact["fields"] == ["shop", "receipt"] and fact["duplicate_rows"] == 2
        bad = op("preview", dict(joined["output"], fields=fact["fields"], subset="duplicate"))
        assert bad["matched"] == 2 and {row[0] for row in bad["rows"]} == {"A"}
        # An unkeyed feed becomes one row per group. Reuse the method on a
        # second role without relying on a table name or an authored Catalog note.
        batches = dict(flow["nodes"][1], id="batches",
                       code="SELECT shop AS site, oid AS batch, SUM(price) AS amount FROM items GROUP BY shop, oid")
        detail = dict(id="detail", kind="sql", x=1, y=1, inputs=["batches", "lines"], code=(
            "SELECT b.site, b.batch AS ticket, l.price FROM batches b "
            "JOIN lines l ON b.site=l.shop AND b.batch=l.oid"))
        transferred = dict(flow, flow="batch", nodes=[batches, flow["nodes"][1], detail])
        grouped = op("run", dict(definition=transferred))
        by_id = {r["id"]: r for r in grouped["results"]}
        initial, = by_id["batches"]["grain_checks"]
        assert initial["fields"] == ["site", "batch"] and initial["basis"] == ["group_by"]
        assert initial["distinct"] == 2 and not initial["duplicate_rows"]
        amplified, = by_id["detail"]["grain_checks"]
        assert amplified["fields"] == ["site", "ticket"] and amplified["duplicate_rows"] == 2

        # The revision preserves names but changes granularity. The explicit
        # comparison is measured on the new output, not inherited indefinitely.
        batches["code"] = "SELECT shop AS site, oid AS batch, price AS amount FROM items"
        changed = op("run", dict(definition=transferred, resume=grouped["id"]))
        changed_nodes = {r["id"]: r for r in changed["results"]}
        comparison, = changed_nodes["batches"]["grain_checks"]
        assert comparison["basis"] == ["previous_group"] and comparison["duplicate_rows"] == 2
        assert not changed_nodes["detail"]["grain_checks"]
        assert op("preview", dict(changed_nodes["batches"]["output"], fields=comparison["fields"],
                                  subset="duplicate"))["matched"] == 2
        assert not op("run", dict(definition=transferred, target="batches"))["results"][0]["grain_checks"]
        result = first["results"]
        assert result[-1]["error"] == "FLOW_VIOLATIONS"
        preview = op("preview", result[-1]["output"])
        assert preview["rows"] == [["A", "60", "30"]], preview
        p = op("preview", result[2]["output"])
        profile = dict(zip([col[0] for col in p["columns"]], p["rows"][0], strict=True))
        assert profile["left_amplified_rows"] == "1" and profile["inner_rows"] == "3"
        # Relaxing a threshold or skipping the check is not evidence that the
        # original test accepted the new calculation.
        relaxed = op("run", dict(definition=dict(flow, params={"tolerance": 100}), target="audit", resume=first["id"]))
        assert relaxed["results"][-1]["rows"] == 0
        assert relaxed["comparison"]["changed_nodes"] == ["audit"]
        assert not relaxed["comparison"]["unchanged_checks_now_empty"]
        partial = op("run", dict(definition=flow, target="orders", resume=first["id"]))
        assert partial["comparison"]["previous_errors"] == {"audit": "FLOW_VIOLATIONS"}
        assert not partial["comparison"]["unchanged_checks_now_empty"]
        flow["nodes"][3]["code"] = ("SELECT o.shop, sum(o.paid) AS revenue, sum(l.subtotal) AS expected "
                                   "FROM orders o JOIN (SELECT shop, oid, sum(price) AS subtotal FROM lines "
                                   "GROUP BY shop, oid) l USING (shop, oid) GROUP BY o.shop")
        rerun = op("run", dict(definition=flow, target="audit", resume=first["id"]))
        assert [r["status"] for r in rerun["results"]] == ["cached", "cached", "success", "success"], rerun
        assert rerun["results"][-1]["rows"] == 0
        assert rerun["comparison"] == dict(base_run=first["id"], changed_nodes=["totals"],
                                           previous_errors={"audit": "FLOW_VIOLATIONS"},
                                           unchanged_checks_now_empty=["audit"])
        from engine.pi_host.flows import _history_summary
        summary = _history_summary(rerun, None)
        assert summary["comparison"] == rerun["comparison"] and "matches_recorded_file" not in summary
        assert "query_result" not in json.dumps(summary) and "warnings" not in json.dumps(summary)
        assert _history_summary(first, None)["errors"] == {"audit": "FLOW_VIOLATIONS"}
        assert _history_summary(dict(first, file_sha="a"*64), "a"*64)["matches_recorded_file"]
        assert not _history_summary(dict(first, file_sha="a"*64), "b"*64)["matches_recorded_file"]
        assert first["results"][0]["query_result"] and rerun["results"][-1]["query_result"]
        assert not any(r.get("query_result") for r in rerun["results"] if r["status"] == "cached")
        assert rerun["results"][0]["output"] == first["results"][0]["output"]
        assert "totals/subquery · shop, oid" in rerun["results"][-1]["grouping"]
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
        # A project file cannot grant execution. The same host returns typed tables,
        # reports safe line diagnostics, and authorizes derived data like any other input.
        from engine.pi_host.compute_env import configure
        py = flow["nodes"][-1]
        py.update(database_id="", resource_version="", code="result = inputs['orders']")
        assert op("run", python)["results"][-1]["error"] == "FLOW_REVIEW_REQUIRED"
        if configure({})["compute_python"]:
            py["code"] = "df = inputs['orders'].to_pandas()\nresult = df['missing']"
            python["reviewed"] = {"external": py["code"]}
            bad = op("run", python)["results"][-1]
            assert bad["error"] == "FLOW_PYTHON_ERROR" and "KeyError" in bad["warnings"][0], bad
            py["code"] = ("import polars as pl\nresult = pl.from_arrow(inputs['orders']).with_columns("
                          "(pl.col('paid') + params['tolerance']).alias('net'))")
            python["reviewed"] = {"external": py["code"]}
            flow["nodes"].append(dict(id="summary", inputs=["external"], code="SELECT SUM(net) AS n FROM external",
                                      kind="sql", x=10, y=10))
            python["target"] = "summary"
            live = op("run", python)
            assert live["results"][-1]["status"] == "success", live
            assert op("preview", live["results"][-1]["output"])["rows"] == [["70"]]
            assert op("activity", {})["runs"] == [live]
        # A failed check stops dependents, not independent branches.
        flow["nodes"].append(dict(id="decision", inputs=["audit"], kind="sql",
                                  code="SELECT count(*) AS n FROM audit", x=2, y=2))
        flow["nodes"][4]["code"] = "SELECT shop FROM totals WHERE revenue > 0"
        blocked = op("run", dict(definition=flow, target="decision", resume=rerun["id"]))
        assert blocked["results"][-1]["status"] == "blocked"
        flow["nodes"][0]["inputs"] = ["audit"]
        op("run", dict(definition=flow), 400)


def test_group_key_requires_a_complete_direct_projection():
    from dlcs.dbfox_data.backend.flow_links import projected_group_key
    from dlcs.dbfox_data.backend.sql.readonly_query import parse_single_readonly_query

    def key(sql):
        return projected_group_key(parse_single_readonly_query(sql, "duckdb"))

    assert key("SELECT b, s.a AS customer FROM sales s GROUP BY s.a, b") == ("customer", "b")
    assert key("SELECT a FROM sales GROUP BY a,b") is None
    assert key("SELECT a AS b FROM sales GROUP BY b") is None
    assert key("SELECT a, a AS b FROM sales GROUP BY a") is None
    assert key("SELECT a, SUM(b) AS A FROM sales GROUP BY a") is None
    assert key("SELECT a, b FROM sales GROUP BY a, ROLLUP(b)") is None
    assert key("SELECT a, b FROM sales GROUP BY GROUPING SETS ((a), (a,b))") is None
    assert key("SELECT a FROM sales GROUP BY 1") is None
    assert key("SELECT a FROM (SELECT a FROM sales GROUP BY a) s") is None
    assert key("SELECT a FROM sales GROUP BY a UNION ALL SELECT a FROM sales GROUP BY a") is None


def test_temporal_evidence_and_projection_positions():
    from types import SimpleNamespace
    from dlcs.dbfox_data.backend.engineering import temporal_evidence
    from dlcs.dbfox_data.backend.sql.guardrail import projection_star_locations

    step = SimpleNamespace(id="pairs", kind="sql", code=(
        "SELECT CASE WHEN date(a.sent) < CAST(b.arrived AS DATE) THEN 1 ELSE 0 END AS earlier, "
        "date_trunc('hour',a.sent) AS slot, CAST(b.arrived AS TIMESTAMP) AS arrived, "
        "date('2025-01-01') AS cutoff FROM a JOIN b USING(id)"))
    assert set(temporal_evidence(step)) == {"pairs.earlier · DAY ← arrived, sent", "pairs.slot · HOUR ← sent"}
    assert projection_star_locations(
        "WITH q AS (SELECT t.*, COUNT(*) AS n FROM t)\nSELECT * FROM q", "duckdb"
    ) == ["1:21", "2:8"]


def test_analysis_flow(tmp_path):
    subprocess.run([sys.executable, "-m", "verification.tests.bench.test_analysis_flow", str(tmp_path)], check=True)


if __name__ == "__main__":
    verify(Path(sys.argv[1]))
