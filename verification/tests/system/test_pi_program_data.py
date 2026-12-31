"""Exercise the new command channel with a real registered Data tool and SQLite cursor."""
from decimal import Decimal
from hashlib import sha256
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
from engine.pi_host.bridge import _local_lineage
from engine.pi_host.session import recovery_turn
from engine.pi_host.arrow_stream import encode
from engine.pi_host.compute import dbfox
from engine.pi_host.compute_env import CLIENT
from engine.pi_host.program_data import ProgramData, DATABASE, WORKSPACE
from engine.tools.materialization import materialize_tools
from verification.tests.system.test_catalog_knowledge import Catalog


def test_recoverable_delivery_needs_a_settled_tool_turn():
    run = SimpleNamespace(status="failed", error_code="AGENT_DELIVERY_INCOMPLETE",
                          cancel_requested=False, result_json="{}")
    assert recovery_turn(run) is None
    run.result_json = json.dumps({"pi_checkpoint": "completed-tools"})
    assert recovery_turn(run) == "completed-tools"
    run.cancel_requested = True
    assert recovery_turn(run) is None
    run.cancel_requested = False
    run.error_code = "AGENT_RUNTIME_ERROR"
    assert recovery_turn(run) is None


def test_only_visible_paths_link_local_results_to_programs(tmp_path, monkeypatch):
    from verification.tests.system.test_workspace_mutation_safety import _modules
    _, service = _modules()
    folder = service.WorkspaceService(tmp_path, mutation_database=tmp_path / "state.sqlite3")
    monkeypatch.chdir(tmp_path)
    program = tmp_path / "analysis.sql"
    program.write_text("SELECT 1")
    with dbfox.track("source.dbfox.json", inputs=["analysis.sql"], outputs=["out.parquet"]):
        (tmp_path / "out.parquet").write_bytes(b"first")
    with dbfox.track("report.dbfox.json", inputs=["out.parquet"], outputs=["decision.md"]):
        (tmp_path / "decision.md").write_text("private-report")
    # This consumer sorts before both producers, so a single forward pass misses it.
    with dbfox.track("brief.dbfox.json", inputs=["decision.md"], outputs=["brief.md"]):
        (tmp_path / "brief.md").write_text("private-brief")
    (tmp_path / "out.parquet").write_bytes(b"second")
    with dbfox.track("other.dbfox.json", inputs=["out.parquet"], outputs=["other.md"]):
        (tmp_path / "other.md").write_text("unrelated")
    (tmp_path / "invalid.dbfox.json").write_text("{")
    (tmp_path / "outside.dbfox.json").write_text(json.dumps(dict(
        format="dbfox.files.v1", inputs={"../outside.py": "a" * 64}, outputs={"other.md": "b" * 64})))
    visible = sorted(p.name for p in tmp_path.iterdir())
    partial = _local_lineage(folder, [n for n in visible if n != "out.parquet"])
    assert [link["receipt"] for link in partial] == ["brief.dbfox.json"]
    before = _local_lineage(folder, visible)
    assert len(before) == 4
    assert before[0]["upstream_version_unmatched"] == ["out.parquet"]
    assert before[0]["receipt"] == "other.dbfox.json"
    program.write_text("SELECT 2")
    links = {l["receipt"]: l for l in _local_lineage(folder, visible)}
    assert links["source.dbfox.json"]["program_changed"] == ["analysis.sql"]
    assert links["report.dbfox.json"]["recheck_upstream"] == ["out.parquet"]
    assert links["brief.dbfox.json"]["recheck_upstream"] == ["decision.md"]
    assert "recheck_upstream" not in links["other.dbfox.json"]
    assert "private-report" not in json.dumps(links) and "SELECT" not in json.dumps(links)
    program.write_bytes(b"\0")
    unchecked = {l["receipt"]: l for l in _local_lineage(folder, visible)}
    assert unchecked["source.dbfox.json"]["program_unchecked"] == ["analysis.sql"]
    program.write_text("SELECT 3")
    with dbfox.track("source.dbfox.json", inputs=["analysis.sql"], outputs=["out.parquet"], replace=True):
        (tmp_path / "out.parquet").write_bytes(b"second")
    rerun = {l["receipt"]: l for l in _local_lineage(folder, visible)}
    assert rerun["report.dbfox.json"]["upstream_version_unmatched"] == ["out.parquet"]
    assert "upstream_version_unmatched" not in rerun["other.dbfox.json"]
    assert rerun["brief.dbfox.json"]["recheck_upstream"] == ["decision.md"]
    assert not any("program_changed" in link for link in rerun.values())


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
        program = (sql + "\r\n").encode()
        (tmp_path / "read.sql").write_bytes(program)
        subprocess.run([sys.executable, "-I", str(CLIENT / "dbfox.py"), "query", "sales",
                        "--sql-file", "read.sql", "--output", "result.parquet"], cwd=tmp_path, check=True)
        assert pq.ParquetFile(tmp_path / "result.parquet").metadata.num_rows == 9001
        query = "SELECT id FROM readings WHERE id >= :start AND label = :group_name"
        params = dict(start=9000, group_name="sample")
        with dbfox.query_arrow("sales", query, parameters=dict(params, group_name="x' OR 1=1 --")) as reader:
            assert reader.read_all().num_rows == 0
        with pytest.raises(RuntimeError, match="named SQL placeholders"):
            dbfox.query_file("sales", query, output, parameters={"start": 1}, replace=True)
        assert pq.ParquetFile(output).metadata.num_rows == 9001
        (tmp_path / "filter.sql").write_text(query, encoding="utf8")
        (tmp_path / "scope.json").write_text(json.dumps(params), encoding="utf8")
        def preview(*options):
            return json.loads(subprocess.check_output([sys.executable, "-I", str(CLIENT / "dbfox.py"),
                "query", "sales", "--format", "preview", *options], cwd=tmp_path))
        sample = preview("--sql-file", "read.sql")
        assert sample["row_count"] == 9001 and sample["truncated"] and len(sample["rows"]) == 25
        assert sha256(program).hexdigest() in channel.completed_sql
        assert preview("--sql-file", "filter.sql", "--params-file", "scope.json") == {
            "columns": ["id"], "rows": [[9000], [9001]], "row_count": 2, "truncated": False}
        subprocess.run([sys.executable, "-I", str(CLIENT / "dbfox.py"), "query", "sales",
                        "--sql-file", "filter.sql", "--params-file", "scope.json",
                        "--receipt", "scope.dbfox.json", "--output", "tail.parquet"], cwd=tmp_path, check=True)
        assert pq.read_table(tmp_path / "tail.parquet")["id"].to_pylist() == [9000, 9001]
        receipt = json.loads((tmp_path / "scope.dbfox.json").read_bytes())
        assert set(receipt["inputs"]) == {"filter.sql", "scope.json"} and "sample" not in str(receipt)
        with pytest.raises(FileExistsError):
            dbfox.query_file("sales", sql, output)
        dbfox.query_file("sales", sql + " LIMIT 1", output, replace=True)
        assert pq.ParquetFile(output).metadata.num_rows == 1
        successful = channel.completed_sql.copy()
        with pytest.raises(RuntimeError):
            dbfox.query_file("sales", "DELETE FROM readings", tmp_path / "bad.parquet")
        assert not (tmp_path / "bad.parquet").exists()
        # A result can fail after the first valid batch in a dynamically typed database.
        catalog.execute("UPDATE readings SET label = X'0102' WHERE id = 9000")
        with pytest.raises(RuntimeError):
            dbfox.query_file("sales", sql + " ASC", tmp_path / "partial.parquet")
        assert not (tmp_path / "partial.parquet").exists()
        with pytest.raises(RuntimeError):
            dbfox.query_file("sales", sql, output, replace=True)
        assert pq.ParquetFile(output).metadata.num_rows == 1
        assert channel.completed_sql == successful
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
