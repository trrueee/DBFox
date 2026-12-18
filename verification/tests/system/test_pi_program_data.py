"""Exercise the new command channel with a real registered Data tool and SQLite cursor."""
from decimal import Decimal
from io import BytesIO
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
        with pytest.raises(RuntimeError):
            dbfox.query_file("sales", "DELETE FROM readings", tmp_path / "bad.parquet")
        assert not (tmp_path / "bad.parquet").exists()
        # A result can fail after the first valid batch in a dynamically typed database.
        catalog.execute("UPDATE readings SET label = X'0102' WHERE id = 9000")
        with pytest.raises(RuntimeError):
            dbfox.query_file("sales", sql, tmp_path / "partial.parquet")
        assert not (tmp_path / "partial.parquet").exists()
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
