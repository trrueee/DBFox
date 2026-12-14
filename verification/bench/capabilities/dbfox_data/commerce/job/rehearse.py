"""Exercise the synthetic fixture through fresh CLI processes, retaining raw JSON.

All approvals in this rehearsal are test-only plan digests from a new private
workspace with the repository's synthetic data. Never use this as an approval bot.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import platform
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from engineering.local_job import canonical, digest, file_hash
from .model import MARTS


MODULE = "verification.bench.capabilities.dbfox_data.commerce.job"


def require(ok: bool, rule: str) -> None:
    if not ok:
        raise RuntimeError(rule)


def rehearse(out: Path) -> None:
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    evidence = out / "cli"
    evidence.mkdir()
    traces = []
    with TemporaryDirectory(prefix="dbfox-development-") as temporary:
        work = Path(temporary).resolve() / "job"

        def cli(label, action, *args, code=0):
            start = perf_counter_ns()
            process = subprocess.run(
                [sys.executable, "-m", MODULE, action, str(work), *args], timeout=120,
                capture_output=True, check=False,
            )
            elapsed = (perf_counter_ns() - start) / 1_000_000
            (evidence / f"{label}.json").write_bytes(process.stdout)
            stages = [x for x in process.stderr.decode("utf-8", errors="replace").splitlines()
                      if x.startswith("DBFOX_ENGINE_STAGE ")]
            trace = {"label": label, "action": action, "arguments": list(args),
                     "returncode": process.returncode, "process_wall_ms": round(elapsed, 2),
                     "stdout_sha256": sha256(process.stdout).hexdigest(), "stages": stages}
            traces.append(trace)
            with (out / "cli.jsonl").open("a", encoding="utf-8") as log:
                log.write(canonical(trace) + "\n")
            require(process.returncode == code, label)
            if code == 0 and action == "readback":
                require(any('"ready"' in stage for stage in stages), "missing product startup")
            return json.loads(process.stdout)

        fixture = cli("01-init", "init")
        base = cli("02-plan", "plan")
        cli("03-no-approval", "run", "--approve", "wrong", code=2)
        first = cli("04-build", "run", "--approve", base["plan_sha256"])
        repeat = cli("05-repeat", "run", "--approve", base["plan_sha256"])
        require(repeat == {**first, "reused": True}, "duplicate")
        original = cli("06-old", "status", "--job-id", first["job_id"])
        require(original["report"]["week"] == {
            "orders_paid": 5, "paid_cent": 9000, "cohort_refund_cent": 900, "cohort_net_cent": 8100,
            "cash_refund_cent": 1400, "cash_net_cent": 7600,
        }, "base")
        a = cli("07-catalog", "readback")
        b = cli("08-reopen", "readback")
        require(b == {**a, "reopened": True}, "old receipt")
        update = cli("09-plan-corrected", "plan", "--variant", "corrected")
        cli("10-wrong-plan", "run", "--variant", "corrected", "--approve", base["plan_sha256"], code=2)
        changed = cli("11-corrected", "run", "--variant", "corrected", "--approve", update["plan_sha256"])
        require(changed["report"]["week"] == {
            "orders_paid": 5, "paid_cent": 9100, "cohort_refund_cent": 910, "cohort_net_cent": 8190,
            "cash_refund_cent": 1410, "cash_net_cent": 7690,
        } and changed["job_id"] != first["job_id"], "corrected")
        bad = cli("12-plan-malformed", "plan", "--variant", "malformed")
        args = ("--variant", "malformed", "--approve", bad["plan_sha256"])
        failed = cli("13-failed", "run", *args, code=3)
        retry = cli("14-retry", "run", *args, "--retry-failed", code=3)
        require(len(retry["attempts"]) == 2 and retry["job_id"] == failed["job_id"]
                and all(t["checks"]["line_balance"] == 1 for t in retry["attempts"]), "bad data")
        cli("15-bad-readback", "readback", "--job-id", failed["job_id"], code=2)
        cli("16-reuse-history", "run", "--approve", base["plan_sha256"])
        latest = cli("17-head", "status")
        require(latest == {k: v for k, v in changed.items() if k != "reused"}, "head changed")
        old = cli("18-history", "readback", "--job-id", original["job_id"])
        require(old == b, "old receipt changed")
        current = cli("19-catalog-new", "readback")
        reopened = cli("20-reopen-new", "readback")
        require(reopened == {**current, "reopened": True}, "new receipt")
        cli("21-unknown", "status", "--job-id", "not-a-job", code=2)

        samples = out / "synthetic"
        samples.mkdir()
        for name, expected in fixture["inputs"].items():
            require(file_hash(work / name) == expected, "source changed")
            shutil.copyfile(work / name, samples / name)
        rows: dict[str, dict[str, dict[str, list]]] = {}
        for label, job, receipt in (("base", original, b), ("corrected", latest, reopened)):
            folder = samples / label
            folder.mkdir()
            require(job["job_id"] == receipt["job_id"] == "job_" + digest(job["plan"]), "plan binding")
            require(job["report"]["checks"] and not any(job["report"]["checks"].values()), "quality")
            for name, spec in job["files"].items():
                shutil.copyfile(work / job["version_dir"] / name, folder / name)
                require(file_hash(folder / name) == spec["sha256"], "corrupt file")
            rows[label] = {}
            with sqlite3.connect((folder / "projection.sqlite").as_uri() + "?mode=ro", uri=True) as db:
                for name in MARTS:
                    table = receipt["tables"][name]
                    require(all(table["checks"].values()) and table["denial_status"] == [404, 401, 409], "scope")
                    values = db.execute(f"SELECT * FROM {name} ORDER BY 1").fetchall()
                    require(digest(values) == job["report"]["assets"][name]["rows_sha256"], name)
                    rows[label][name] = {"columns": MARTS[name], "rows": values}
            db.close()
        require(rows["base"]["mart_stock"]["rows"] == [
            ("0007", 7, 6100, 5, 2), ("0088", 2, 1900, 3, 0),
            ("0999", 2, 0, None, None), ("7", 1, 1000, 0, 1),
        ], "stock baseline")
        require(rows["corrected"]["mart_stock"]["rows"][0] == ("0007", 7, 6200, 9, 0), "stock correction")
        require(len(list(work.glob("job_*"))) == 2 and not list(work.glob(".pending-*")), "output count")
        (out / "rows.json").write_text(canonical(rows), encoding="utf-8")
        summary = {
            "mode": "synthetic deterministic DBFox development job, zero model calls",
            "os": platform.system(), "machine": platform.machine(), "python": platform.python_version(),
            "base": original["report"]["week"], "corrected": latest["report"]["week"],
            "cli_processes": len(traces), "successful_versions": 2, "malformed_attempts_rejected": 2,
            "same_head_after_failure": True, "historical_replay_no_rollback": True,
            "successful_readbacks_including_reopens": sum(bool(t["stages"]) for t in traces),
            "startup": "engine.main:app ASGI lifespan; no network listener or Electron",
            "raw": "cli/*.json is unedited stdout. cli.jsonl has action, arguments, status, wall time and startup stages.",
            "limitations": "fixed local sources; full rebuild, not incremental; SQLite export, not native DuckDB registration",
        }
        (out / "summary.json").write_text(canonical(summary), encoding="utf-8")
        print(canonical(summary))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new report directory")
    rehearse(parser.parse_args().output.resolve())
