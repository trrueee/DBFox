"""Integration tests against the same UTF-8 worker used by CLI and workbench."""
from __future__ import annotations

from contextlib import closing, contextmanager
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

import duckdb
import pytest


@contextmanager
def worker(root):
    with subprocess.Popen([sys.executable, str(Path(__file__).with_name("worker.py").resolve())],
                          cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True, encoding="utf-8") as child:
        def call(op, *, error=False, **args):
            child.stdin.write(json.dumps({"op": op, "args": args}, ensure_ascii=False) + "\n")
            child.stdin.flush()
            response = json.loads(child.stdout.readline())
            assert response["ok"] != error, response
            return response["error" if error else "value"]
        try:
            yield call
        finally:
            child.stdin.close()
            assert child.wait(timeout=10) == 0


def run(call, sql):
    plan = call("sql_validate", sql=sql)
    return call("sql_execute_readonly", validation_artifact_id=plan["validation_artifact_id"])


def test_workspace(tmp_path):
    with closing(sqlite3.connect(tmp_path / "销售.sqlite")) as db:
        db.executescript("""
            CREATE TABLE orders (order_id INTEGER PRIMARY KEY, market TEXT);
            CREATE TABLE items (order_id INTEGER REFERENCES orders(order_id), sku TEXT, price DECIMAL(12,2));
            INSERT INTO orders VALUES (9007199254740993, '上海'), (2, NULL);
            INSERT INTO items VALUES (9007199254740993, 'x', 19.75), (2, 'y', 2.00);
        """)
    inventory = tmp_path / "inventory.csv"
    inventory.write_text("sku,units\nx,3\ny,5\n", encoding="utf-8")
    with worker(tmp_path) as call:
        call("source_add", path="销售.sqlite", source_id="sales")
        call("source_add", path="inventory.csv")
        meta = call("schema_inspect", source_id="sales", table="items")
        assert {link["kind"] for link in meta["relations"]} == {"candidate", "foreign_key"}
        assert call("schema_inspect", source_id="sales", table="orders")["keys"] == ["order_id"]
        assert call("schema_search", query="各国市场的销量")[0]["column"] in {"units", "market"}
        attr = dict(source_id="sales", table="orders", column="market")
        profile = call("column_profile", **attr)
        assert profile["nulls"] == 1 and profile["top"] == [{"value": "上海", "count": 1}]
        attr = dict(source_id="inventory", table="data", column="units")
        call("knowledge_set", **attr, term="在途件数", description="运输中，未入仓")
        assert "确认口径 在途件数" in call("schema_search", query="每个商品在途件数是多少")[0]["reasons"]
        call("knowledge_set", **attr, term="在途件数", remove=True)
        assert not call("schema_inspect", source_id="inventory", table="data")["knowledge"]
        call("knowledge_set", **attr, term="在途件数")
        query = """
            WITH cart AS (SELECT * FROM sales.items JOIN inventory.data USING (sku))
            SELECT order_id, market, price * units AS amount
            FROM cart JOIN sales.orders USING (order_id) ORDER BY order_id
        """
        plan = call("sql_validate", sql=query)
    with worker(tmp_path) as call:
        validated = dict(validation_artifact_id=plan["validation_artifact_id"])
        assert call("sql_execute_readonly", **validated, sql="SELECT 1", error=True)
        page = call("sql_execute_readonly", **validated)
        assert page["rows"] == [[2, None, "10.00"], ["9007199254740993", "上海", "59.25"]]
        result = call("python_run", inputs=[page["id"]], code=(
            "frame = next(iter(frames.values()))\n"
            "result = frame.assign(gross=frame.amount * 2)\n"
            "print('完成')"
        ))
        assert result["stdout"].strip() == "完成"
        assert result["rows"][1] == ["9007199254740993", "上海", "59.25", "118.50"]
        summary = run(call, f"SELECT SUM(gross) AS gross FROM {result['id']}")
        assert summary["rows"] == [["138.50"]]
        latest, python, initial = call("results")
        assert call("results", id=page["id"]) == [initial]
        assert call("results", offset=1, limit=1) == [python]
        assert call("results", limit=1) == [latest]
        assert not call("results", offset=3)
        assert call("results", id="result_missing", error=True)
        assert call("results", offset=-1, error=True)
        assert call("results", limit=101, error=True)
        assert latest["inputs"] == [result["id"]] and python["inputs"] == [page["id"]]
        assert initial["sources"] == ["inventory", "sales"]
        inventory.write_text("sku,units\nx,4\ny,6\n", encoding="utf-8")
        assert call("sql_execute_readonly", **validated, error=True)
        assert not call("schema_search", query="在途件数")
        call("source_add", path="inventory.csv")
        assert not call("schema_inspect", source_id="inventory", table="data")["knowledge"]
        assert call("sql_execute_readonly", **validated, error=True)
        assert run(call, query)["rows"][0][-1] == "12.00"
        call("source_remove", source_id="sales")
        assert call("sql_validate", sql=query, error=True)
        assert call("result_page", id=page["id"], offset=1, limit=1)["rows"] == page["rows"][1:]
        (tmp_path / initial["path"]).write_bytes(b"changed")
        assert call("result_page", id=page["id"], error=True)
        assert call("results", id=page["id"], error=True)


def test_readonly_sql_and_formats(tmp_path):
    from openpyxl import Workbook
    book = Workbook()
    book.active.title = "地区表"
    book.active.append(["region", "manager"])
    book.active.append(["North", "Ada"])
    book.save(tmp_path / "owners.xlsx")
    with duckdb.connect(str(tmp_path / "shop.duckdb")) as con:
        con.execute("CREATE TABLE region (region VARCHAR PRIMARY KEY, revenue DECIMAL(10,2))")
        con.execute("INSERT INTO region VALUES ('North', 0.10)")
    (tmp_path / "logs.jsonl").write_text('{"region":"North","clicks":30}\n', encoding="utf-8")
    (tmp_path / "extra.tsv").write_text("value\tamount\tzip\n12\t0.10\t00123\n", encoding="utf-8")
    with worker(tmp_path) as call:
        call("source_add", path=str(Path(__file__).resolve()), error=True)
        for path in ("owners.xlsx", "shop.duckdb", "logs.jsonl", "extra.tsv"):
            call("source_add", path=path)
        sql = """SELECT manager, clicks, revenue FROM owners."地区表"
                 JOIN shop.region USING (region) JOIN logs.data USING(region)"""
        assert run(call, sql)["rows"] == [["Ada", 30, "0.10"]]
        for forbidden in (
            "DROP TABLE shop.region", "UPDATE shop.region SET revenue=0", "SELECT 1; SELECT 2",
            "COPY shop.region TO 'file.csv'", "SELECT * FROM read_csv('extra.tsv')",
            "SELECT * FROM './extra.tsv'", "SELECT * FROM query('SELECT 1')",
            "ATTACH 'shop.duckdb' AS shop", "SELECT * FROM missing.data",
        ):
            assert call("sql_validate", sql=forbidden, error=True)
        assert run(call, "SELECT * FROM extra.data")["rows"] == [[12, "0.10", "00123"]]
        timestamp = run(call, "SELECT '2026-01-01 09:00:00+08:00'::timestamptz AS ts")["rows"][0][0]
        from datetime import datetime
        assert datetime.fromisoformat(timestamp) == datetime.fromisoformat("2026-01-01T01:00:00Z")
        assert run(call, "SELECT * FROM range(100)")["total"] == 100
        assert call("python_run", code="print('printed')")["rows"][0][0].strip() == "printed"


def test_public_uci_cross_source(tmp_path):
    data = Path(__file__).resolve().parents[2] / "training/runs/uci"
    if not data.is_dir():
        pytest.skip("Build the public data with training.commerce_data to run this integration test")
    with worker(tmp_path) as call:
        for name in ("retail/invoices", "retail/line_items"):
            file = data / (name + ".parquet")
            shutil.copyfile(file, tmp_path / file.name)
            call("source_add", path=file.name)
        shutil.copytree(data / "visits", tmp_path / "visits")
        call("source_add", path="visits")
        hits = call("schema_search", query="各国家销量和金额", limit=3)
        assert {h["column"] for h in hits} == {"market", "price_mills", "units"}
        assert hits[0]["relations"][0]["column"] == "invoice_id"
        assert {h["column"] for h in call("schema_search", query="不同渠道的访客成交率", limit=3)} == {
            "traffic_source", "visitor_type", "purchased"
        }
        assert call("schema_search", query="quantity", limit=1)[0]["column"] == "units"
        assert call("schema_search", query="订单编号", limit=1)[0]["ambiguities"]["订单编号"] == 2
        link = call("schema_inspect", source_id="line_items", table="data", profile_relations=True)["relations"][0]
        assert link["profile"]["cardinality"] == "many-to-one"
        assert link["profile"]["inner_rows"] == 541909 and not link["profile"]["left_unmatched"]
        profile = call("schema_inspect", source_id="visits", table="sessions", profile_relations=True)
        assert profile["relations"][0]["profile"]["cardinality"] == "one-to-one"
        retail = run(call, "SELECT COUNT(*) AS n, SUM(units * price_mills) AS mills "
                           "FROM invoices.data JOIN line_items.data USING(invoice_id)")
        assert retail["rows"] == [[541909, "9747747934"]]
        augmented = call("python_run", inputs=[retail["id"]], code=(
            "result = next(iter(frames.values())).copy()\n"
            "result['gbp'] = result.mills / 1000"
        ))
        assert augmented["rows"][0][-1] == "9747747.934"
        visits = run(call, "SELECT COUNT(*) AS n, COUNT(*) FILTER(WHERE purchased) AS orders "
                           "FROM visits.sessions JOIN visits.engagement USING(session_id)")
        assert visits["rows"] == [[12330, 1908]]


def test_key_evidence_and_ambiguous_knowledge(tmp_path):
    with closing(sqlite3.connect(tmp_path / "shop.db")) as db:
        db.executescript("""
            CREATE TABLE orders (id INTEGER PRIMARY KEY, payment_value REAL);
            CREATE TABLE products (market TEXT, sku TEXT, PRIMARY KEY(market, sku));
            CREATE TABLE items (region TEXT, stock_code TEXT, FOREIGN KEY(region, stock_code) REFERENCES products);
            INSERT INTO orders VALUES (1, 10), (2, 29);
            INSERT INTO products VALUES ('UK', 'A'), ('CN', 'A'), ('CN', 'B');
            INSERT INTO items VALUES ('UK', 'A'), ('UK', 'A'), ('UK', 'B'), (NULL, 'A');
        """)
    receipts = tmp_path / "receipts.csv"
    receipts.write_text("order_id,amount\n1,10\n2,20\n2,8\n3,35\n", encoding="utf-8")
    with worker(tmp_path) as call:
        call("source_add", path="shop.db")
        call("source_add", path="receipts.csv")
        links = call("schema_inspect", source_id="shop", table="items", profile_relations=True)["relations"]
        assert len(links) == 2 and links[0]["constraint"] == links[1]["constraint"]
        assert all(link["profile"] == {
            "left_rows": 4, "right_rows": 3, "left_nulls": 1, "right_nulls": 0,
            "left_unmatched": 1, "right_unmatched": 2, "left_duplicate_keys": 1, "right_duplicate_keys": 0,
            "inner_rows": 2, "cardinality": "many-to-one",
        } for link in links)
        reverse = call("schema_inspect", source_id="shop", table="products", profile_relations=True)
        assert reverse["relations"][0]["kind"] == "referenced_by"
        assert reverse["relations"][0]["profile"]["cardinality"] == "one-to-many"
        shop = dict(source_id="shop", table="orders")
        extra = dict(source_id="receipts", table="data")
        link, = call("schema_inspect", **shop, profile_relations=True)["relations"]
        assert (link["column"], link["target_column"], link["kind"]) == ("id", "order_id", "candidate")
        assert link["profile"]["inner_rows"] == 3 and link["profile"]["right_unmatched"] == 1
        assert call("schema_search", query="支付金额", limit=1)[0]["column"] == "payment_value"
        call("knowledge_set", **shop, column="payment_value", term="实收", description="按订单汇总")
        call("knowledge_set", **extra, column="amount", term="实收", description="按流水汇总")
    with worker(tmp_path) as call:
        hit, = call("schema_search", query="上周实收", limit=1)
        assert hit["ambiguities"] == {"实收": 2}
        assert hit["knowledge"] == [{"term": "实收", "description": "按流水汇总"}]
        receipts.write_text("order_id,amount\n1,20\n", encoding="utf-8")
        assert not call("schema_inspect", **shop)["relations"]
        hit, = call("schema_search", query="上周实收")
        assert "ambiguities" not in hit and hit["knowledge"][0]["description"] == "按订单汇总"


def test_refresh_and_export(tmp_path):
    from openpyxl import load_workbook

    with worker(tmp_path) as call:
        source = tmp_path / "orders.csv"
        source.write_text("units\n10\n", encoding="utf-8")
        call("source_add", path="orders.csv")
        root = run(call, "SELECT sum(units) AS quantity FROM orders.data")["id"]
        child = run(call, f'SELECT "{root}".quantity * 2 AS units FROM "{root}"')["id"]
        fixed = call("python_run", code=(
            "from pathlib import Path\n"
            "Path('once').touch(exist_ok=False)\n"
            "result=pd.DataFrame({'k':[1]})"
        ))["id"]
        end = run(call, f"SELECT a.quantity + b.units + c.k AS n, '{root}' AS label, '=1+1' AS note "
                        f"FROM {root} a, {child} b, {fixed} c")
        assert end["rows"] == [["31", root, "=1+1"]]
        call("result_refresh", id=fixed, error=True)
        source.write_text("units\n20\n", encoding="utf-8")
        page = call("result_refresh", id=end["id"])
        assert page["rows"] == [["61", root, "=1+1"]]
        assert page["fixed_inputs"] == [fixed]
        assert page["refreshed"][fixed] == fixed
        assert call("result_page", id=end["id"])["rows"] == end["rows"]
        graph = call("results")
        assert len(graph) == 7 and graph[0]["refreshed_from"] == end["id"]
        assert graph[0]["inputs"] == [page["refreshed"][root], page["refreshed"][child], fixed]
        assert graph[1]["inputs"] == [page["refreshed"][root]]
        for fmt in ("parquet", "jsonl", "csv", "tsv", "xlsx"):
            path = f"out/full.{fmt}"
            exported = call("result_export", id=page["id"], path=path)
            assert exported["total"] == 1 and exported["format"] == fmt
            assert (tmp_path / path).exists()
            call("result_export", id=page["id"], path=path, error=True)
            if fmt == "parquet":
                assert exported["checksum"] == graph[0]["checksum"]
        call("result_export", id=page["id"], path="../outside.csv", error=True)
        with closing(load_workbook(tmp_path / "out/full.xlsx", read_only=True)) as book:
            assert list(book.active.values)[1] == ("61", root, "=1+1")
            assert book.active["C2"].data_type == "s"
        assert json.loads((tmp_path / "out/full.jsonl").read_text(encoding="utf-8"))["note"] == "=1+1"
        assert "'=1+1" in (tmp_path / "out/full.csv").read_text(encoding="utf-8")
