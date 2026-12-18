"""Read historical execution records without launching or recovering processes."""

from __future__ import annotations

import codecs
import platform
import sys
import time
from collections.abc import Callable
from threading import Lock

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from engine.diagnostics.logs import redact_sensitive_text
from engine.json_codec import load_object
from engine.local_execution.command import ExecutionError, LogCursorError
from engine.local_execution.contracts import (
    ACTIVE_STATES, ExecutionScope, JobPage, JobView, LogLine,
)
from engine.local_execution.records import LocalExecutionJob, LocalExecutionLog
from engine.resource import ResourceScopeRef

_TOTAL_LOG_BYTES = 256 * 1024 * 1024
_LOG_TTL_MS = 7 * 24 * 60 * 60 * 1000


def supported() -> bool:
    return sys.platform == "win32" and platform.machine().lower() in {"amd64", "x86_64"} and (
        sys.getwindowsversion().build >= 22000
    )


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


class ExecutionHistory:
    def __init__(
        self, session_factory: Callable[[], Session],
        resolve_workspace: Callable[[ResourceScopeRef], object],
    ) -> None:
        if not supported():
            raise RuntimeError("Managed local execution requires Windows 11 x64")
        self._sessions = session_factory
        self.resolve_workspace = resolve_workspace
        self._lock = Lock()
        self._next_sweep = 0.0
        with self._sessions() as db, db.begin():
            # A new Sidecar never tries to recover or re-run a command by PID.
            db.execute(update(LocalExecutionJob).where(LocalExecutionJob.state.in_(ACTIVE_STATES)).values(
                state="interrupted", reason="sidecar_restarted", active_processes=None,
                stdin_open=False, output_finalized=False, finished_at=_now_ms(),
            ))
            self._sweep(db)

    @staticmethod
    def _view(job: LocalExecutionJob) -> JobView:
        command = load_object(job.command_json)
        return JobView.model_validate({
            "id": job.id, "run_id": job.run_id, "state": job.state, "reason": job.reason,
            **{key: command[key] for key in (
                "executable", "argv", "shell_script", "cwd", "lifetime", "interactive", "timeout_seconds",
            )},
            "stdin_open": job.stdin_open, "root_exit_code": job.root_exit_code,
            "active_processes": job.active_processes, "output_finalized": job.output_finalized,
            "first_cursor": job.first_cursor, "last_cursor": job.last_cursor, "retained_bytes": job.retained_bytes,
            "duration_ms": max(0, (job.finished_at or _now_ms()) - job.created_at),
        })

    def _require_job(self, db: Session, job_id: str, scope: ExecutionScope) -> LocalExecutionJob:
        job = db.get(LocalExecutionJob, job_id)
        if job is None or (
            job.session_id, job.workspace_id, job.workspace_generation
        ) != (scope.session_id, scope.workspace.id, scope.workspace.version):
            raise ExecutionError("The execution Job is unavailable in this conversation and Workspace binding.")
        return job

    def list_jobs(self, scope: ExecutionScope) -> list[JobView]:
        self.resolve_workspace(scope.workspace)
        with self._sessions() as db:
            rows = db.scalars(select(LocalExecutionJob).where(
                LocalExecutionJob.session_id == scope.session_id,
                LocalExecutionJob.workspace_id == scope.workspace.id,
                LocalExecutionJob.workspace_generation == scope.workspace.version,
            ).order_by(LocalExecutionJob.created_at.desc()).limit(40))
            return [self._view(row) for row in rows]

    def page(self, scope: ExecutionScope, job_id: str, after: int, limit: int, *, tail: bool = False) -> JobPage:
        self.resolve_workspace(scope.workspace)
        with self._lock, self._sessions() as db, db.begin():
            self._sweep(db)
            job = self._require_job(db, job_id, scope)
            if after > job.last_cursor:
                raise LogCursorError("The log cursor is beyond the last recorded output. Use after=0 or tail=true to resume retained output.")
            floor = job.first_cursor - 1
            within_snapshot = (LocalExecutionLog.job_id == job_id, LocalExecutionLog.cursor <= job.last_cursor)
            if tail:
                latest = list(db.scalars(select(LocalExecutionLog.cursor).where(
                    *within_snapshot, func.length(LocalExecutionLog.data) > 0,
                ).order_by(LocalExecutionLog.cursor.desc()).limit(limit)))
                cursor = max(latest[-1] - 1 if latest else floor, floor)
            else:
                cursor = max(after, floor)
            rows = list(db.scalars(select(LocalExecutionLog).where(
                *within_snapshot, LocalExecutionLog.cursor > cursor,
            ).order_by(LocalExecutionLog.cursor).limit(limit + 2 if tail else limit)))
            stream_ends = dict(db.execute(select(LocalExecutionLog.stream, func.max(LocalExecutionLog.cursor)).where(
                *within_snapshot,
            ).group_by(LocalExecutionLog.stream)).all())
            decoders = {}
            chunks = []
            for row in rows:
                stream = row.stream
                if stream not in decoders:
                    decoder = codecs.getincrementaldecoder("utf-8")("replace")
                    if cursor > floor:
                        prior = list(db.scalars(select(LocalExecutionLog.data).where(
                            LocalExecutionLog.job_id == job_id, LocalExecutionLog.stream == stream,
                            LocalExecutionLog.cursor <= cursor,
                        ).order_by(LocalExecutionLog.cursor.desc()).limit(3)))
                        if prior:
                            # UTF-8 can carry up to three bytes across arbitrarily
                            # small pipe reads. Priming one row loses that state.
                            decoder.decode(b"".join(reversed(prior))[-3:])
                    decoders[stream] = decoder
                # The collector persists an empty row at each pipe's EOF. It
                # lets readers flush a pending character after advancing past
                # earlier bytes, without blocking the independent other pipe.
                # Terminal legacy Jobs may predate these EOF rows.
                final = not row.data or (job.state not in ACTIVE_STATES and row.cursor == stream_ends[stream])
                content = decoders[stream].decode(row.data, final=final)
                if content:
                    chunks.append(LogLine(
                        cursor=row.cursor, stream=stream,
                        text=redact_sensitive_text(content),
                    ))
            next_cursor = rows[-1].cursor if rows else cursor
            return JobPage(
                job=self._view(job), chunks=chunks, next_cursor=next_cursor,
                cursor_expired=after < floor, has_more=next_cursor < job.last_cursor,
            )

    def _sweep(self, db: Session) -> None:
        now = time.monotonic()
        if now < self._next_sweep:
            return
        self._next_sweep = now + 10
        total = db.scalar(select(func.coalesce(func.sum(LocalExecutionJob.retained_bytes), 0)))
        oldest = _now_ms() - _LOG_TTL_MS
        for job in db.scalars(select(LocalExecutionJob).where(
            LocalExecutionJob.finished_at.is_not(None), LocalExecutionJob.retained_bytes > 0,
        ).order_by(LocalExecutionJob.finished_at)):
            if total <= _TOTAL_LOG_BYTES and job.finished_at >= oldest:
                break
            db.execute(delete(LocalExecutionLog).where(LocalExecutionLog.job_id == job.id))
            total -= job.retained_bytes
            job.first_cursor, job.retained_bytes = job.last_cursor + 1, 0
