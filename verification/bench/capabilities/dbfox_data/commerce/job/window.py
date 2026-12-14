"""Opt in the audited local job readback to a generic calendar result view.

The publisher owns both controlled directories. No DB path, caller's query,
raw values, endpoint, bearer credential, or client-supplied grant is exported.
"""
from __future__ import annotations

from datetime import date, timedelta
from hashlib import sha256
from pathlib import Path
import re

import yaml

from engineering.local_job import Json, LocalJobs, Rejected, canonical, digest, file_hash
from ..runtime import API, Console


def register_window(console: Console, runtime: Path, job: LocalJobs, record: Json, receipt: Json) -> None:
    table = receipt["tables"]["mart_day"]
    artifact_id = table["artifact_ids"][2]
    if not re.fullmatch("artifact_[a-f0-9]{32}", artifact_id):
        raise Rejected("window_identity")
    item = console.json("GET", f"{API}/projects/{console.project}/artifacts/{artifact_id}")
    model = record["plan"]["model"]
    asset = record["report"]["assets"]["mart_day"]
    frozen = table["resource_ref"]
    projection = job.root / record["version_dir"] / "projection.sqlite"
    current = console.operation("profiles.list")
    # The receipt may have been moved or edited. Do not bind a lookalike file.
    actual = [db["database_name"] for group in current["profiles"]
              if group["profile"]["provider"] == "sqlite" and group["profile"]["is_read_only"]
              for db in group["databases"] if db["id"] == frozen["id"]]
    if (job.status(job.job_id) != record or record["state"] != "succeeded"
            or actual != [str(projection)] or file_hash(projection) != receipt["projection_sha256"]
            or item["session_id"] != table["session"] or item["run_id"] != table["run"]
            or item["resource_refs"] != [frozen] or item["type"] != "dbfox.data.result_view"
            or item["schema_version"] != 2 or item["status"] != "completed"
            or item["payload"]["sourceSqlArtifactId"] != table["artifact_ids"][1]
            or item["payload"]["queryFingerprint"] != table["query_fingerprint"]
            or item["payload"]["columns"] != asset["columns"] or item["payload"]["truncated"]
            or item["payload"]["rowCount"] != len(table["rows"]) or len(table["rows"]) != asset["rows"]):
        raise Rejected("window_source")
    end = (date.fromisoformat(model["end_exclusive"]) - timedelta(days=1)).isoformat()
    binding = {
        "format": "published_calendar_v1", "asset": "mart_day",
        "job_project": job.grant.project, "job_id": job.job_id,
        "inputs": record["plan"]["inputs"], "model_sha256": record["plan"]["model_sha256"],
        "projection_sha256": receipt["projection_sha256"], "rows_sha256": digest(table["rows"]),
        "project_id": console.project, "session_id": item["session_id"], "run_id": item["run_id"],
        "artifact_id": item["id"], "artifact_version": item["version"],
        "sql_artifact_id": table["artifact_ids"][1], "database_id": frozen["id"],
        "resource_version": frozen["version"], "query_fingerprint": table["query_fingerprint"],
        "day_field": "local_day", "start": model["start_inclusive"], "end": end,
        "offset": model["offset"], "unit": "分",
        "measures": [
            {"field": "cohort_net_cent", "label": "原订单净额",
             "meaning": f"按付款日归属，扣除这些订单截至 {end} 的成功退款。筛选日期不改变退款截止日。"},
            {"field": "cash_net_cent", "label": "净现金流",
             "meaning": "只按资金实际发生日汇总，扣除当日全部成功退款，含早期订单的退款。"},
        ],
    }
    data = runtime / "dlcs" / "data" / "dbfox.data"
    _write_once(data / "published-windows-v1", artifact_id, "binding", binding)
    _register_guide(data, binding, record)


def _register_guide(data: Path, binding: Json, record: Json) -> None:
    """Opt in exactly this reviewed model, not any asset with similar names."""
    model = record["plan"]["model"]
    checks = record["report"]["checks"]
    if (model["asset"] != "commerce_week" or model["version"] != "1.0.0"
            or model["currency"] != "CNY" or model["unit"] != "cent" or model["offset"] != "+08:00"
            or checks.get("independent.mart_day") != 0 or checks.get("reopened.mart_day") != 0
            or checks.get("projection_roundtrip") != 0 or any(checks.values())):
        return
    folder = Path(__file__).resolve().parent
    skill = (folder / "skills" / "reconcile-net-sales" / "SKILL.md").read_text(encoding="utf-8")
    header, method = skill.removeprefix("---\n").split("\n---\n", 1)
    meta = yaml.safe_load(header)
    # Verify the registered SQL bytes before normalizing checkout line endings
    # to compare them against the independently versioned dictionary.
    fingerprints = {}
    for name in ("int_paid", "int_returns", "int_cohort", "mart_day"):
        sql = (folder / "models" / (name + ".sql")).read_bytes()
        if sha256(sql).hexdigest() != model["sql_sha256"][name]:
            return
        fingerprints[name] = sha256(sql.replace(b"\r\n", b"\n")).hexdigest()
    if digest(fingerprints) != meta["metadata"]["sql_sha256"]:
        return
    guide = {
        "format": "published_guide_v1", "status": "synthetic_checked",
        "artifact_id": binding["artifact_id"], "binding_sha256": digest(binding),
        "currency": model["currency"], "name": meta["name"], "version": meta["metadata"]["version"],
        "description": meta["description"], "method": method.strip(),
    }
    scope = [binding["project_id"], binding["database_id"], binding["resource_version"]]
    _write_once(data / "published-guides-v1", digest(scope), "guide", guide)


def _write_once(folder: Path, identifier: str, kind: str, payload: Json) -> None:
    if folder.is_symlink() or folder.resolve() != folder or not (folder.parent / "state.sqlite3").is_file():
        raise Rejected("window_storage")
    folder.mkdir(mode=0o700, exist_ok=True)
    target = folder / (identifier + ".json")
    content = canonical({kind: payload, kind + "_sha256": digest(payload)})
    if target.is_symlink():
        raise Rejected("window_storage")
    try:
        with target.open("x", encoding="utf-8") as output:
            output.write(content)
    except FileExistsError:
        if target.stat().st_size > 16_384 or target.read_text(encoding="utf-8") != content:
            raise Rejected("window_conflict") from None
