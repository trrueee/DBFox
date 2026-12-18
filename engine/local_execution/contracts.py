from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from engine.resource import ResourceScopeRef

WORKSPACE_KIND = "dbfox.workspace.root"
JobState = Literal["starting", "running", "stopping", "exited", "start_failed",
                   "cancelled", "timed_out", "interrupted", "unknown"]
ACTIVE_STATES = ("starting", "running", "stopping")


@dataclass(frozen=True, slots=True)
class ExecutionScope:
    session_id: str
    workspace: ResourceScopeRef


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class JobView(Contract):
    id: str
    run_id: str
    state: JobState
    reason: str | None
    executable: str
    argv: list[str]
    shell_script: str | None
    cwd: str
    lifetime: Literal["foreground", "background"]
    interactive: bool
    stdin_open: bool
    timeout_seconds: int
    root_exit_code: int | None
    active_processes: int | None
    output_finalized: bool
    first_cursor: int
    last_cursor: int
    retained_bytes: int
    duration_ms: int


class LogLine(Contract):
    cursor: int
    stream: Literal["stdout", "stderr"]
    text: str


class JobPage(Contract):
    job: JobView
    chunks: list[LogLine]
    next_cursor: int
    cursor_expired: bool
    has_more: bool


class JobInput(Contract):
    job_id: str = Field(pattern=r"^job_[0-9a-f]{32}$")
