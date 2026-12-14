"""One-shot, host-owned jobs with versioned files and an atomic publication pointer.

A trusted local host instantiates Grant and supplies a registered Python adapter.
This is not a sandbox or a remote API. Never accept callables, grants or source
paths from model output. A SQL Console run is not a Data Job.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4


Json = dict[str, Any]
Build = Callable[[Path, dict[str, bytes]], Json]
MAX_INPUT = 4 * 1024 * 1024
MAX_OUTPUT = 32 * 1024 * 1024
TARGET = "isolated-development"
FILES = ("warehouse.duckdb", "projection.sqlite")


def canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))


def digest(value: object) -> str:
    return sha256(canonical(value).encode()).hexdigest()


def _now() -> str:
    return datetime.now(UTC).isoformat()


class Rejected(Exception):
    """A safe-to-persist quality rule ID; no raw rows, paths or SQL errors."""

    def __init__(self, rule: str, checks: Json | None = None) -> None:
        if not re.fullmatch(r"[a-z_0-9.]{1,96}", rule):
            raise ValueError("Bad rule ID")
        self.rule = rule
        self.checks = checks or {}
        super().__init__(rule)


@dataclass(frozen=True)
class Grant:
    project: str
    root: Path
    sources: tuple[tuple[str, str, str], ...]  # owner ID, relative file, exact SHA-256
    model_sha256: str
    target: str = TARGET
    can_publish: bool = False


def _safe_file(path: Path, limit: int) -> None:
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= limit:
        raise PermissionError("file_unavailable")
    if any(os.path.lexists(str(path) + suffix) for suffix in ("-wal", "-shm", "-journal", ".wal")):
        raise PermissionError("unsealed_database")


def file_hash(path: Path, limit: int = MAX_OUTPUT) -> str:
    _safe_file(path, limit)
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _outputs(folder: Path) -> Json:
    if folder.is_symlink() or not folder.is_dir() or {p.name for p in folder.iterdir()} != set(FILES):
        raise Rejected("output_layout")
    return {name: {"bytes": (folder / name).stat().st_size, "sha256": file_hash(folder / name)}
            for name in FILES}


@contextmanager
def _writer(root: Path) -> Iterator[sqlite3.Connection]:
    # A separate SQLite lock survives registry commits but is released by OS
    # process death. No automatic retry, no distributed lease or daemon.
    lock, registry = root / "writer.sqlite", root / "jobs.sqlite"
    if lock.is_symlink() or registry.is_symlink():
        raise PermissionError("invalid_registry")
    with closing(sqlite3.connect(lock, timeout=15)) as guard:
        guard.execute("BEGIN IMMEDIATE")
        with closing(sqlite3.connect(registry, timeout=15)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS jobs(
                    id TEXT PRIMARY KEY, project TEXT NOT NULL, state TEXT NOT NULL, record TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS heads(
                    project TEXT NOT NULL, asset TEXT NOT NULL, job_id TEXT NOT NULL,
                    PRIMARY KEY(project, asset)
                );
            """)
            yield db


def _save(db: sqlite3.Connection, record: Json) -> None:
    db.execute(
        "INSERT INTO jobs VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
        "state=excluded.state, record=excluded.record",
        (record["job_id"], record["plan"]["project"], record["state"], canonical(record)),
    )


def _load(db: sqlite3.Connection, project: str, job_id: str) -> Json | None:
    row = db.execute("SELECT record FROM jobs WHERE id=? AND project=?", (job_id, project)).fetchone()
    if not row:
        return None
    record = json.loads(row[0])
    if record["job_id"] != job_id or record["plan"]["project"] != project or "job_" + digest(record["plan"]) != job_id:
        raise Rejected("corrupt_registry")
    return record


class LocalJobs:
    """The host owns the root, the frozen grant and the fixed model adapter."""

    def __init__(self, grant: Grant, project: str, model: Json, build: Build) -> None:
        if (not grant.project or project != grant.project or grant.target != TARGET
                or not grant.root.is_dir() or grant.root.is_symlink()
                or grant.model_sha256 != digest(model)):
            raise PermissionError("scope_or_model_not_granted")
        if not grant.sources or len({s[0] for s in grant.sources}) != len(grant.sources):
            raise PermissionError("invalid_sources")
        self.grant = grant
        self.root = grant.root.resolve(strict=True)
        self.build = build
        self.plan: Json = {
            "project": project, "target": TARGET, "model": model, "model_sha256": grant.model_sha256,
            "inputs": {name: version for name, _, version in grant.sources},
            "outputs": list(FILES), "retry": "explicit-only",
        }
        self.job_id = "job_" + digest(self.plan)

    def _inputs(self) -> dict[str, bytes]:
        snapshots = {}
        for name, basename, version in self.grant.sources:
            if not re.fullmatch(r"[a-z0-9_-]+\.sqlite", basename):
                raise PermissionError("source_not_local")
            path = self.root / basename
            _safe_file(path, MAX_INPUT)
            with path.open("rb") as stream:
                raw = stream.read(MAX_INPUT + 1)
            if len(raw) > MAX_INPUT or sha256(raw).hexdigest() != version:
                raise PermissionError("source_generation_changed")
            snapshots[name] = raw
        return snapshots

    def status(self, job_id: str | None = None) -> Json:
        """Read by ID or last good head, scoped to this exact model and source grant."""
        registry = self.root / "jobs.sqlite"
        if registry.is_symlink() or not registry.is_file():
            raise LookupError("no_job")
        project, asset = self.grant.project, self.plan["model"]["asset"]
        with closing(sqlite3.connect(registry.as_uri() + "?mode=ro", uri=True)) as db:
            if job_id is None:
                row = db.execute("SELECT job_id FROM heads WHERE project=? AND asset=?", (project, asset)).fetchone()
                job_id = row[0] if row else ""
            record = _load(db, project, job_id)
        if not record or job_id != self.job_id or digest(self.plan) != job_id[4:]:
            raise LookupError("job_unavailable_in_scope")
        return self._verified(record)

    def _verified(self, record: Json) -> Json:
        if record["state"] == "succeeded":
            folder = self.root / record["version_dir"]
            if (not re.fullmatch(self.job_id + r"_[a-f0-9]{32}", record["version_dir"])
                    or record["files"] != _outputs(folder)):
                raise Rejected("output_digest")
        return record

    def run(self, approval_sha256: str, *, retry_failed: bool = False) -> Json:
        if (not self.grant.can_publish or digest(self.plan["model"]) != self.grant.model_sha256
                or digest(self.plan) != approval_sha256 or self.job_id != "job_" + approval_sha256):
            raise PermissionError("publish_not_approved")
        snapshots = self._inputs()
        with _writer(self.root) as db:
            rec = _load(db, self.grant.project, self.job_id)
            if rec and rec["state"] == "succeeded":
                return {"reused": True, **self._verified(rec)}
            if rec and rec["state"] == "running":
                # No other live writer can own this registry while we hold the lock.
                rec["state"] = "interrupted"
                rec["attempts"][-1].update(state="interrupted", detected_at=_now())
                with db:
                    _save(db, rec)
            if rec and not retry_failed:
                return {"reused": True, **rec}
            rec = rec or {"job_id": self.job_id, "plan": self.plan, "attempts": []}
            attempt = {"number": len(rec["attempts"]) + 1, "state": "running", "started_at": _now(),
                       "approved_plan_sha256": approval_sha256}
            rec["attempts"].append(attempt)
            rec["state"] = "running"
            with db:
                _save(db, rec)
            try:
                with TemporaryDirectory(dir=self.root, prefix=".pending-") as tmp:
                    stage = Path(tmp)
                    report = self.build(stage, dict(snapshots))
                    if not report["checks"] or any(n != 0 for n in report["checks"].values()):
                        raise Rejected("quality_failed", report["checks"])
                    files = _outputs(stage)
                    if self._inputs() != snapshots:
                        raise Rejected("source_changed")
                    version = self.job_id + "_" + uuid4().hex
                    published = self.root / version
                    stage.rename(published)
                attempt.update(state="succeeded", finished_at=_now())
                success = {**rec, "state": "succeeded", "files": files, "version_dir": version, "report": report}
                # A crash before commit can leave an unreferenced directory, never
                # a half-published current version. Previous files aren't replaced.
                with db:
                    _save(db, success)
                    db.execute("INSERT INTO heads VALUES (?,?,?) ON CONFLICT(project,asset) "
                               "DO UPDATE SET job_id=excluded.job_id",
                               (self.grant.project, self.plan["model"]["asset"], self.job_id))
                return {"reused": False, **success}
            except Exception as exc:
                attempt.update(state="failed", finished_at=_now(),
                               rule=exc.rule if isinstance(exc, Rejected) else "build_or_publish_error",
                               checks=exc.checks if isinstance(exc, Rejected) else {})
                rec["state"] = "failed"
                with db:
                    _save(db, rec)
                if not isinstance(exc, Rejected):
                    raise
                return {"reused": False, **rec}
