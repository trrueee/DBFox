"""Data Job acceptance: executable offline model + authenticated product readback."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import duckdb
import pytest

from engineering.local_job import LocalJobs, Rejected, digest, file_hash
from verification.bench.capabilities.dbfox_data.commerce.job import model
from verification.bench.capabilities.dbfox_data.commerce.job.fixture import create, jobs, resolve


ROOT = Path(__file__).resolve().parents[3]
MODULE = "verification.bench.capabilities.dbfox_data.commerce.job"
BASE_DAYS = [
    ("2026-10-01", 2, 3500, 300, 3200, 600, 2900),
    ("2026-10-02", 1, 1000, 0, 1000, 200, 800),
    ("2026-10-03", 0, 0, 0, 0, 0, 0),
    ("2026-10-04", 1, 0, 0, 0, 0, 0),
    ("2026-10-05", 0, 0, 0, 0, 0, 0),
    ("2026-10-06", 0, 0, 0, 0, 0, 0),
    ("2026-10-07", 1, 4500, 600, 3900, 600, 3900),
]
BASE_STOCK = [
    ("0007", 7, 6100, 5, 2), ("0088", 2, 1900, 3, 0),
    ("0999", 2, 0, None, None), ("7", 1, 1000, 0, 1),
]


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "local"
    create(path)
    return path


def run(job, retry=False):
    return job.run(digest(job.plan), retry_failed=retry)


def read(job, name):
    rec = job.status(job.job_id)
    folder = job.root / rec["version_dir"]
    sql = f"SELECT * FROM {name} ORDER BY 1"
    with duckdb.connect(str(folder / "warehouse.duckdb"), read_only=True, config=model.CONFIG) as db:
        assert db.execute("SELECT current_setting('enable_external_access')").fetchone() == (False,)
        native = db.execute(sql).fetchall()
    with closing(sqlite3.connect((folder / "projection.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
        assert {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")} == set(model.MARTS)
        assert native == db.execute(sql).fetchall()
    return native


def test_cohort_cash_stock_and_independent_oracle(root):
    job = jobs(root, "base", publish=True)
    result = run(job)
    assert result["state"] == "succeeded" and not result["reused"]
    assert result["job_id"] == "job_" + digest(result["plan"])
    assert result["plan"]["inputs"] == {key: file_hash(root / file) for key, file, _ in job.grant.sources}
    assert read(job, "mart_day") == BASE_DAYS
    assert read(job, "mart_stock") == BASE_STOCK
    assert result["report"]["week"] == {
        "orders_paid": 5, "paid_cent": 9000, "cohort_refund_cent": 900, "cohort_net_cent": 8100,
        "cash_refund_cent": 1400, "cash_net_cent": 7600,
    }
    assert result["report"]["assets"]["int_cohort"]["rows"] == 5
    assert not any(result["report"]["checks"].values())
    assert result["plan"]["model"]["lineage"]["mart_stock"]["inputs"] == ["t_basket_12", "inv_07", "int_cohort"]
    assert not (root / "runtime").exists()


def test_versioning_dedup_and_failure_never_replace_the_last_good_head(root):
    base, corrected, broken = (jobs(root, v, publish=True) for v in ("base", "corrected", "malformed"))
    first = run(base)
    again = run(jobs(root, "base", publish=True))
    assert again == {**first, "reused": True}
    second = run(corrected)
    assert second["job_id"] != first["job_id"]
    assert second["files"] != first["files"]
    assert second["report"]["week"] == {
        "orders_paid": 5, "paid_cent": 9100, "cohort_refund_cent": 910, "cohort_net_cent": 8190,
        "cash_refund_cent": 1410, "cash_net_cent": 7690,
    }
    assert read(corrected, "mart_day")[4] == ("2026-10-05", 0, 0, 0, 0, 10, -10)
    assert read(corrected, "mart_stock")[0] == ("0007", 7, 6200, 9, 0)
    assert run(base)["reused"]  # A cached old job must NOT roll back the head.
    assert resolve(root, None)[1] == corrected.status()
    failure = run(broken)
    assert failure["state"] == "failed" and "version_dir" not in failure
    assert failure["attempts"][0]["checks"]["line_balance"] == 1
    assert run(broken) == {**failure, "reused": True}
    retry = run(broken, retry=True)
    assert retry["job_id"] == failure["job_id"] and len(retry["attempts"]) == 2
    assert resolve(root, None)[1] == corrected.status()
    assert read(base, "mart_day") == BASE_DAYS
    assert len(list(root.glob("job_*"))) == 2
    assert not list(root.glob(".pending-*"))


def test_concurrent_same_plan_publishes_exactly_once(root):
    candidates = [jobs(root, "base", publish=True) for _ in range(3)]
    with ThreadPoolExecutor(max_workers=3) as pool:
        responses = list(pool.map(run, candidates))
    assert sorted(r["reused"] for r in responses) == [False, True, True]
    assert len({r["version_dir"] for r in responses}) == 1
    assert all(len(r["attempts"]) == 1 for r in responses)


def test_process_interruption_requires_explicit_retry(root):
    def interrupt(_folder, _inputs):
        raise KeyboardInterrupt

    job = jobs(root, "base", publish=True)
    with pytest.raises(KeyboardInterrupt):
        run(LocalJobs(job.grant, job.grant.project, job.plan["model"], interrupt))
    assert job.status(job.job_id)["state"] == "running"
    interrupted = run(job)
    assert interrupted["state"] == "interrupted"
    assert not list(root.glob("job_*"))
    retried = run(job, retry=True)
    assert retried["job_id"] == interrupted["job_id"]
    assert [a["state"] for a in retried["attempts"]] == ["interrupted", "succeeded"]


def test_rollback_when_pointer_commit_fails(root):
    first, update = jobs(root, "base", publish=True), jobs(root, "corrected", publish=True)
    run(first)
    with closing(sqlite3.connect(root / "jobs.sqlite")) as db, db:
        db.execute("CREATE TRIGGER stop_publish BEFORE UPDATE ON heads BEGIN "
                   "SELECT RAISE(ABORT,'simulated commit fault'); END")
    with pytest.raises(sqlite3.IntegrityError, match="simulated"):
        run(update)
    assert first.status()["job_id"] == first.job_id
    failed = update.status(update.job_id)
    assert failed["state"] == "failed" and "files" not in failed
    assert "simulated" not in str(failed)
    assert read(first, "mart_day") == BASE_DAYS


@pytest.mark.parametrize(("change", "rule"), [
    ("UPDATE t_trade_01 SET paid_utc='2026-02-29T12:00:00Z' WHERE trade_no='A01'", "timestamp.paid_utc"),
    ("UPDATE t_trade_01 SET paid_utc=NULL WHERE trade_no='A01'", "trade_domain"),
    ("UPDATE t_reverse_03 SET returned_utc='2026-09-01T00:00:00Z' WHERE reverse_no='R03'", "refund_domain"),
    ("UPDATE t_reverse_03 SET returned_cent=850 WHERE reverse_no='R03'", "refund_balance"),
    ("UPDATE t_basket_12 SET trade_no='MISSING' WHERE detail_no=4", "line_order"),
    ("UPDATE t_trade_01 SET settled_cent=1.5 WHERE trade_no='A04'", "integer.settled_cent"),
    ("UPDATE t_basket_12 SET units=0 WHERE detail_no=4", "line_domain"),
    ("UPDATE inv_07 SET available_units=-5 WHERE site='east'", "stock_domain"),
    ("ALTER TABLE inv_07 ADD COLUMN stale TEXT", "columns.inv_07"),
    ("DROP TABLE t_reverse_03", "table_set.orders"),
    ("ALTER TABLE inv_07 RENAME TO old;"
     "CREATE TABLE inv_07(item_code TEXT, site TEXT, available_units INTEGER);"
     "INSERT INTO inv_07 SELECT * FROM old UNION ALL SELECT * FROM old; DROP TABLE old", "stock_unique"),
])
def test_bad_source_rejected_even_with_approved_new_content(root, change, rule):
    job = jobs(root, "base", publish=True)
    key = "stock" if "inv_07" in change else "orders"
    path = root / f"base-{key}.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(change)
    updated = tuple((name, file, file_hash(root / file)) for name, file, _ in job.grant.sources)
    grant = replace(job.grant, sources=updated)
    candidate = LocalJobs(grant, grant.project, job.plan["model"], job.build)
    result = run(candidate)
    last = result["attempts"][-1]
    assert result["state"] == "failed"
    assert last["rule"] == rule or last["checks"].get(rule, 0) > 0
    assert not list(root.glob("job_*"))


def test_source_scope_and_plan_approval_before_any_job_write(root):
    readonly = jobs(root, "base")
    with pytest.raises(PermissionError):
        run(readonly)
    good = jobs(root, "base", publish=True)
    with pytest.raises(PermissionError):
        good.run("wrong")
    grant, model_info = good.grant, good.plan["model"]
    for modified, project, spec in (
        (grant, "foreign", model_info),
        (replace(grant, target="production"), grant.project, model_info),
        (grant, grant.project, {**model_info, "version": "changed"}),
    ):
        with pytest.raises(PermissionError):
            LocalJobs(modified, project, spec, good.build)
    restricted = replace(grant, sources=(("orders", "../other.sqlite", "0" * 64),))
    with pytest.raises(PermissionError):
        run(LocalJobs(restricted, grant.project, model_info, good.build))
    source = root / "base-orders.sqlite"
    with closing(sqlite3.connect(source)) as db, db:
        db.execute("UPDATE t_trade_01 SET list_cent=list_cent+1")
    with pytest.raises(PermissionError, match="generation"):
        run(good)
    assert not (root / "jobs.sqlite").exists()


def test_approved_model_version_is_part_of_job_id_and_scope(root):
    v1 = jobs(root, "base", publish=True)
    run(v1)
    spec = {**v1.plan["model"], "version": "1.0.1"}
    grant = replace(v1.grant, model_sha256=digest(spec))
    v2 = LocalJobs(grant, grant.project, spec, v1.build)
    assert v1.job_id != v2.job_id
    with pytest.raises(PermissionError):
        v2.run(digest(v1.plan))
    run(v2)
    assert read(v2, "mart_stock") == BASE_STOCK
    with pytest.raises(LookupError):
        v2.status(v1.job_id)
    other = replace(v1.grant, project="other")
    with pytest.raises(LookupError):
        LocalJobs(other, "other", v1.plan["model"], v1.build).status(v1.job_id)


@pytest.mark.parametrize("file", ["projection.sqlite", "warehouse.duckdb"])
def test_checksum_required_even_on_cache_hit(root, file):
    job = jobs(root, "base", publish=True)
    success = run(job)
    target = root / success["version_dir"] / file
    with target.open("ab") as stream:
        stream.write(b"changed")
    with pytest.raises(Rejected, match="output_digest"):
        run(job)
    with pytest.raises(Rejected, match="output_digest"):
        job.status()


def test_static_dependencies_and_bad_transform_are_detected(root, monkeypatch):
    with pytest.raises(Rejected, match="dependency"):
        model._sql("mart_day", ["period_days"])
    original = model._sql

    def bad_model(name, deps):
        sql = original(name, deps)
        if name == "mart_day":
            sql = sql.replace("AS cash_net_cent", "+ 1 AS cash_net_cent")
        return sql

    baseline = jobs(root, "base", publish=True)
    run(baseline)
    monkeypatch.setattr(model, "_sql", bad_model)
    spec, builder = model.bundle()
    with pytest.raises(PermissionError):
        jobs(root, "base", publish=True)  # old grant cannot authorize the altered SQL
    grant = replace(baseline.grant, model_sha256=digest(spec))
    changed = LocalJobs(grant, grant.project, spec, builder)
    result = run(changed)
    assert result["state"] == "failed"
    assert result["attempts"][0]["checks"]["independent.mart_day"] == 1
    assert baseline.status()["job_id"] == baseline.job_id


def test_process_restart_cli_and_builtin_data_readback(tmp_path):
    path = tmp_path / "cli"

    def call(action, *args, code=0):
        child = subprocess.run(
            [sys.executable, "-m", MODULE, action, str(path), *args],
            cwd=ROOT, capture_output=True, encoding="utf-8", timeout=120,
        )
        assert child.returncode == code, (child.stdout, child.stderr[-1000:])
        if action == "readback" and code == 0:
            assert 'DBFOX_ENGINE_STAGE {"stage":"ready"}' in child.stderr
        return json.loads(child.stdout)

    call("init")
    plan = call("plan")
    call("run", "--approve", "no", code=2)
    first = call("run", "--approve", plan["plan_sha256"])
    assert call("run", "--approve", plan["plan_sha256"]) == {**first, "reused": True}
    assert call("status", "--job-id", first["job_id"])["files"] == first["files"]
    assert call("status", "--job-id", "unknown", code=2)["state"] == "rejected"
    malformed = call("plan", "--variant", "malformed")
    call("run", "--approve", malformed["plan_sha256"], "--variant", "malformed", code=3)
    call("readback", "--job-id", malformed["job_id"], code=2)
    first_read = call("readback")
    again = call("readback", "--job-id", first["job_id"])
    assert again == {**first_read, "reopened": True}
    assert first_read["job_id"] == first["job_id"] and not first_read["reopened"]
    assert first_read["projection_sha256"] == first["files"]["projection.sqlite"]["sha256"]
    for name, table in first_read["tables"].items():
        assert all(table["checks"].values()) and table["denial_status"] == [404, 401, 409]
        assert len(table["artifact_ids"]) == 3 and table["consistency"] == "live_reexecution"
        assert len(table["rows"]) == (7 if name == "mart_day" else 4)
    assert first_read["tables"]["mart_stock"]["rows"][2]["stock"] == "unknown"

    metadata = path / ("readback_" + first["job_id"]) / "runtime" / "metadata.sqlite"
    with closing(sqlite3.connect(metadata)) as db, db:
        assert db.execute("SELECT COUNT(*) FROM agent_runs").fetchone() == (2,)
        assert db.execute("SELECT COUNT(*) FROM agent_artifacts").fetchone() == (6,)
        assert db.execute("SELECT reset_completed_at FROM foundation_runtime_state WHERE id=1").fetchone()[0]
        # Simulate an *old, isolated test fixture* whose creator skipped first
        # startup. Never run a destructive first-start reset on such a receipt.
        db.execute("DELETE FROM foundation_runtime_state")
    refused = call("readback", code=2)
    assert refused["reason"] == "existing_runtime_needs_review"
    with closing(sqlite3.connect(metadata.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("SELECT COUNT(*) FROM agent_artifacts").fetchone() == (6,)
        assert db.execute("SELECT COUNT(*) FROM foundation_runtime_state").fetchone() == (0,)


def test_sealed_sources_and_non_sqlite_input(root):
    original = jobs(root, "base", publish=True)
    wal = root / "base-orders.sqlite-wal"
    wal.write_bytes(b"pending")
    with pytest.raises(PermissionError, match="unsealed"):
        run(original)
    wal.unlink()
    file = root / "base-orders.sqlite"
    file.write_bytes(b"not a database")
    updated = tuple((key, name, file_hash(root / name)) for key, name, _ in original.grant.sources)
    grant = replace(original.grant, sources=updated)
    malformed = LocalJobs(grant, grant.project, original.plan["model"], original.build)
    failure = run(malformed)
    assert failure["state"] == "failed" and failure["attempts"][-1]["rule"] == "sqlite.orders"
    assert not list(root.glob("job_*"))
