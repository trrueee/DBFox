"""Exercise the new command channel with a real registered Data tool and SQLite cursor."""
from decimal import Decimal
from io import BytesIO
import json
import subprocess
import sys
from threading import Event
from types import SimpleNamespace

import duckdb
import pyarrow.ipc as ipc
import pyarrow.parquet as pq
import pytest

from engine.agent.resource_refs import ProjectResourceDescriptor
from engine.pi_host import program_data
from engine.pi_host.arrow_stream import encode
from engine.pi_host.compute import dbfox
from engine.pi_host.compute_env import CLIENT
from engine.pi_host.program_data import ProgramData, DATABASE, WORKSPACE
from engine.tools.materialization import materialize_tools
from verification.tests.system.test_catalog_knowledge import Catalog


def test_local_handover_versions_survive_failed_rerun(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    source = tmp_path / "结算.csv"
    source.write_text("A,17")
    receipt = tmp_path / "月结.dbfox.json"
    report = tmp_path / "复盘.md"
    options = dict(inputs=[source.name], outputs=[report.name], replace=True)
    with dbfox.track(receipt.name, **options):
        report.write_text("17")
    baseline = receipt.read_bytes()
    assert dbfox.check(receipt.name)["files_match"]
    assert b"A,17" not in baseline
    with pytest.raises(RuntimeError, match="Input changed"):
        with dbfox.track(receipt.name, **options):
            source.write_text("A,18")
    assert receipt.read_bytes() == baseline
    report.unlink()
    status = subprocess.run([sys.executable, str(CLIENT / "dbfox.py"), "check", receipt.name], capture_output=True)
    assert status.returncode == 1
    result = json.loads(status.stdout)
    assert not result["files_match"] and not result["live_data_checked"]
    assert result["changes"] == [dict(role="inputs", path=source.name, status="changed"),
                                  dict(role="outputs", path=report.name, status="missing")]
    edited = json.loads(baseline)
    edited["inputs"] = {"../elsewhere": "0" * 64}
    receipt.write_text(json.dumps(edited))
    with pytest.raises(ValueError, match="relative"):
        dbfox.check(receipt.name)


def test_reconcile_independent_inputs(tmp_path):
    import pyarrow as pa

    path = tmp_path / "source.parquet"
    left = pa.table({"site": ["A", "B"], "id": [1, 1], "fee": [20, 10]})
    right = pa.table({"site": ["A", "A", "B"], "id": [1, 1, 1], "fee": [10, 15, 5]})
    pq.write_table(left, path)
    result = dbfox.reconcile(path, right, keys=["site", "id"], amount="fee", examples=1)
    assert result["left_total"] == result["right_total"] == 30
    assert result["unequal_matched_totals"] == 2 and result["right_duplicate_groups"] == 1
    assert result["examples"][0]["totals"] == [20, 25]
    coarse = dbfox.reconcile(left, right, keys=["id"])
    assert coarse["many_to_many_groups"] == 1 and coarse["inner_join_rows"] == 6

    # A late statement must leave an actionable set of keys. A missing price
    # cannot establish a difference even when the other amount is known.
    issues = tmp_path / "差异.parquet"
    partial = pa.table({"site": ["A", "C"], "id": [1, 1], "fee": [None, 10]})
    report = dbfox.reconcile(path, partial, keys=["site", "id"], amount="fee", exceptions=issues)
    assert report["unequal_matched_totals"] == 0 and report["exception_groups"] == 3
    rows = {row["site"]: row for row in pq.read_table(issues).to_pylist()}
    assert rows["A"]["right_missing_amounts"] == 1 and rows["A"]["right_total"] is None
    assert rows["B"]["right_rows"] == 0 and rows["C"]["left_rows"] == 0
    with pytest.raises(FileExistsError):
        dbfox.reconcile(left, left, keys=["site", "id"], exceptions=issues)
    dbfox.reconcile(left, left, keys=["site", "id"], exceptions=issues, replace=True)
    assert pq.read_table(issues).num_rows == 0
    with pytest.raises(ValueError, match="separate"):
        dbfox.reconcile(path, left, keys=["id"], exceptions=path, replace=True)


def test_command_stream_and_preview(tmp_path, monkeypatch):
    catalog = Catalog(tmp_path, """
        CREATE TABLE readings(id INTEGER, label TEXT);
        WITH RECURSIVE n(i) AS (VALUES(1) UNION ALL SELECT i+1 FROM n WHERE i<9001)
        INSERT INTO readings SELECT i, 'sample' FROM n;
    """, "readings")
    sql = "SELECT id, label FROM readings ORDER BY id"
    preview = catalog.call("query_data", database_id=catalog.db, sql=sql)
    assert preview["warnings"] and preview["truncated"] and preview["returned_rows"] == 20
    active = materialize_tools(catalog.registry, execution_mode="agent_autonomous_read")
    snapshot = SimpleNamespace(
        tools=catalog.snapshot.tools, resource_resolvers=catalog.snapshot.resource_resolvers,
        active_dlcs=[SimpleNamespace(dlc_id=k, builtin=True) for k in ("dbfox.data", "dbfox.workspace")],
    )
    host = SimpleNamespace(closed=Event(), control=SimpleNamespace(is_cancel_requested=lambda: False))
    channel = ProgramData(SimpleNamespace(snapshot=snapshot), host, "run", active)
    directory = ProjectResourceDescriptor(kind=WORKSPACE, name="project", id="ours", version="1").to_scope_ref()
    descriptor = ProjectResourceDescriptor(kind=DATABASE, name="sales", id=catalog.db, version=catalog.refs[0].version)
    available = {catalog.db: descriptor}
    channel.resources = lambda: (directory, available)
    channel.resolvers[WORKSPACE] = lambda ref: SimpleNamespace(root=tmp_path)
    monkeypatch.setattr(program_data, "confirm", lambda *args, **kwargs: True)
    try:
        grant = channel.open(dict(root=str(tmp_path), generation="1", command="python", sources=[catalog.db]))
        monkeypatch.setenv("DBFOX_DATA_CHANNEL", grant["DBFOX_DATA_CHANNEL"])
        assert dbfox.sources()[0]["name"] == "sales"
        assert dbfox.inspect("sales", "readings")["inspections"]
        assert dbfox.search("sales", "readings")["searches"]
        with dbfox.query_arrow("sales", sql) as reader:
            assert reader.schema.metadata[b"dbfox.source_id"].decode() == catalog.db
            assert [b.num_rows for b in reader] == [4096, 4096, 809]
        output = tmp_path / "table.parquet"
        dbfox.query_file(catalog.db, sql, output)
        assert pq.ParquetFile(output).metadata.num_rows == 9001
        (tmp_path / "read.sql").write_text(sql, encoding="utf8")
        subprocess.run([sys.executable, "-I", str(CLIENT / "dbfox.py"), "query", "sales",
                        "--sql-file", "read.sql", "--output", "result.parquet"], cwd=tmp_path, check=True)
        assert pq.ParquetFile(tmp_path / "result.parquet").metadata.num_rows == 9001
        with pytest.raises(FileExistsError):
            dbfox.query_file("sales", sql, output)
        dbfox.query_file("sales", sql + " LIMIT 1", output, replace=True)
        assert pq.ParquetFile(output).metadata.num_rows == 1
        with pytest.raises(RuntimeError):
            dbfox.query_file("sales", "DELETE FROM readings", tmp_path / "bad.parquet")
        assert not (tmp_path / "bad.parquet").exists()
        # A result can fail after the first valid batch in a dynamically typed database.
        catalog.execute("UPDATE readings SET label = X'0102' WHERE id = 9000")
        with pytest.raises(RuntimeError):
            dbfox.query_file("sales", sql, tmp_path / "partial.parquet")
        assert not (tmp_path / "partial.parquet").exists()
        with pytest.raises(RuntimeError):
            dbfox.query_file("sales", sql, output, replace=True)
        assert pq.ParquetFile(output).metadata.num_rows == 1
        available.clear()
        with pytest.raises(RuntimeError):
            dbfox.sources()
    finally:
        channel.close()
    with pytest.raises(OSError):
        dbfox.sources()


def test_duckdb_arrow_keeps_decimal_null_and_nanoseconds():
    target = BytesIO()
    with duckdb.connect() as db:
        cursor = db.execute("""
            SELECT 12345678901234567890.12345678::DECIMAL(30,8) AS amount,
                   TIMESTAMP_NS '2026-12-18 00:00:00.123456789' AS stamp, NULL::INTEGER AS missing
        """)
        encode(cursor, "duckdb", target, "arrow", lambda: None, {})
    table = ipc.open_stream(target.getvalue()).read_all()
    assert table["amount"][0].as_py() == Decimal("12345678901234567890.12345678")
    assert table["stamp"][0].value % 1_000_000_000 == 123456789
    assert table["missing"].null_count == 1
