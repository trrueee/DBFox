"""Read a *SQLite projection* via the existing built-in Data/Artifact contracts.

The isolated DBFox host and local Job registry are independent. The receipt binds
their IDs and frozen projection digest. No raw job SQL is sent to the Console.
"""
from __future__ import annotations

from contextlib import closing, redirect_stdout
import json
import os
from pathlib import Path
import secrets
import sqlite3
import sys

from engineering.local_job import Json, LocalJobs, Rejected, canonical, digest
from ..runtime import API, Console
from .model import MARTS
from .window import register_window


QUERIES = {
    "mart_day": "SELECT local_day, orders_paid, paid_cent, cohort_refund_cent, cohort_net_cent, "
                "cash_refund_cent, cash_net_cent FROM mart_day ORDER BY local_day",
    "mart_stock": "SELECT sku, units, paid_cent, COALESCE(CAST(stock AS TEXT), 'unknown') AS stock, "
                  "COALESCE(CAST(shortage AS TEXT), 'unknown') AS shortage FROM mart_stock ORDER BY sku",
}


def _expected(file: Path, record: Json) -> Json:
    result = {}
    with closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True)) as db:
        for name, cols in MARTS.items():
            rows = db.execute(f"SELECT * FROM {name} ORDER BY 1").fetchall()
            if digest(rows) != record["report"]["assets"][name]["rows_sha256"]:
                raise Rejected("asset_digest")
            result[name] = [
                {key: "unknown" if value is None else str(value) for key, value in zip(cols, row, strict=True)}
                for row in rows
            ]
    return result


def _reopen(console: Console, name: str, expected: list, evidence: Json) -> None:
    key = evidence["artifact_ids"][2]
    safety, statement, item = (
        console.json("GET", f"{API}/projects/{console.project}/artifacts/{artifact_id}")
        for artifact_id in evidence["artifact_ids"]
    )
    data = console.json(
        "POST", f"{API}/artifacts/{key}/representations/dbfox.dataframe.v1/read",
        json={"operation": "page", "parameters": {"page": 1, "page_size": 20, "count_mode": "exact"}},
    )
    fields = data["payload"]["fields"]
    names = [f["name"] for f in fields]
    rows = [dict(zip(names, row, strict=True)) for row in zip(*(f["values"] for f in fields), strict=True)]
    if not (
        [safety["id"], statement["id"], item["id"]] == evidence["artifact_ids"]
        and all(rec["run_id"] == evidence["run"] and rec["status"] == "completed"
                and rec["resource_refs"] == [evidence["resource_ref"]] for rec in (safety, statement, item))
        and safety["type"] == "dbfox.data.safety" and safety["payload"]["canExecute"] is True
        and statement["type"] == "dbfox.data.sql" and statement["payload"]["sql"] == QUERIES[name]
        and {"relation": "validated_by", "artifact_id": safety["id"]} in statement["relations"]
        and {"relation": "derived_from", "artifact_id": statement["id"]} in item["relations"]
        and item["type"] == "dbfox.data.result_view"
        and data["source_version"] == evidence["resource_ref"]["version"]
        and data["source_fingerprint"] == evidence["query_fingerprint"]
        and data["consistency"] == "live_reexecution"
        and not (data["payload"]["has_next_page"] or data["payload"]["source_truncated"])
        and names == MARTS[name] and rows == expected == evidence["rows"]
    ):
        raise Rejected("reopen." + name)


def readback(job: LocalJobs, record: Json) -> Json:
    """Start a private in-process sidecar fixture. Use a fresh interpreter per call."""
    if "engine.db" in sys.modules or record["state"] != "succeeded" or job.status(job.job_id) != record:
        raise Rejected("requires_success_and_fresh_process")
    projection = job.root / record["version_dir"] / "projection.sqlite"
    expected = _expected(projection, record)
    target = job.root / ("readback_" + job.job_id)
    receipt = target / "receipt.json"
    runtime = target / "runtime"
    metadata = runtime / "metadata.sqlite"
    for folder in (target, runtime, metadata, receipt, runtime / "dlcs"):
        if folder.is_symlink():
            raise PermissionError("not_private")
    if target.exists() and not receipt.is_file():
        raise Rejected("partial_readback_needs_review")
    old = json.loads(receipt.read_text(encoding="utf-8")) if receipt.exists() else None
    if old is not None and (old["job_id"] != job.job_id or not metadata.is_file()):
        raise Rejected("receipt_binding")
    if old is None:
        target.mkdir(mode=0o700, exist_ok=False)
        runtime.mkdir(mode=0o700)
    elif not old:
        raise Rejected("invalid_receipt")
    for key in ("DBFOX_ALLOW_GUARDRAIL_BYPASS", "DBFOX_BYPASS_CONFIRMATION", "DBFOX_TESTING",
                "DBFOX_SYSTEM_DLC_DIR", "DBFOX_SYSTEM_DLC_MANIFEST"):
        os.environ.pop(key, None)
    os.environ.update(DBFOX_ENGINE_TOKEN=secrets.token_urlsafe(32), DBFOX_PRODUCT_RUNTIME="1",
                      DBFOX_RUNTIME_DIR=str(runtime), DBFOX_DATABASE_URL=f"sqlite:///{metadata.as_posix()}")
    from engine.db import DATABASE_URL, engine
    from engine.security.runtime_reset import FOUNDATION_RUNTIME_VERSION

    if Path(str(DATABASE_URL).removeprefix("sqlite:///")).resolve() != metadata:
        raise Rejected("metadata_not_isolated")
    if old:
        # A first startup can retire legacy session/Artifact rows. Fail closed
        # on previously exported, incomplete or older fixtures; never stamp a
        # marker or silently recreate the result IDs.
        with closing(sqlite3.connect(metadata.as_uri() + "?mode=ro", uri=True)) as check:
            marker = check.execute(
                "SELECT runtime_version, reset_completed_at FROM foundation_runtime_state WHERE id=1"
            ).fetchone()
            if not marker or marker[0] != FOUNDATION_RUNTIME_VERSION or not marker[1]:
                raise Rejected("existing_runtime_needs_review")
    from fastapi.testclient import TestClient
    from engine.main import LOCAL_SECURE_TOKEN, app

    try:
        # Enter the actual product lifespan, including initialize_metadata_database,
        # before registering the first project. No listener or external model.
        with redirect_stdout(sys.stderr), TestClient(app) as client:
            projects = (old["dbfox_project"], old["other_project"]) if old else None
            console = Console(client, {"X-Local-Token": LOCAL_SECURE_TOKEN}, projects=projects)
            if not old:
                source = console.bind_existing(projection, set(MARTS))
                evidence = {name: console.query(source, sql, name, expected[name]) for name, sql in QUERIES.items()}
                if not all(all(item["checks"].values()) for item in evidence.values()):
                    raise Rejected("console_contract")
                data = {
                    "job_id": job.job_id, "job_project": job.grant.project, "dbfox_project": console.project,
                    "other_project": console.other, "database_id": source.database_id,
                    "projection_sha256": source.digest, "tables": evidence,
                    "bridge": "SQLite projection via built-in dbfox.data; not native DuckDB import",
                    "host": "engine.main:app authenticated ASGI, full lifespan",
                }
            else:
                data = old
                for name in QUERIES:
                    _reopen(console, name, expected[name], old["tables"][name])
            overview = console.operation("catalog.overview", database_id=data["database_id"])
            if (overview["table_count"] != len(MARTS) or overview["catalog_status"] != "ready"
                    or data["projection_sha256"] != record["files"]["projection.sqlite"]["sha256"]
                    or data["job_project"] != job.grant.project or job.status(job.job_id) != record
                    or any(t["resource_ref"]["id"] != data["database_id"]
                           or overview["resource_version"] != t["resource_ref"]["version"]
                           or t["source_sha256"] != data["projection_sha256"] for t in data["tables"].values())):
                raise Rejected("binding_changed")
            if not old:
                with receipt.open("x", encoding="utf-8") as stream:
                    stream.write(canonical(data))
            register_window(console, runtime, job, record, data)
            return {**data, "reopened": bool(old)}
    finally:
        engine.dispose()
