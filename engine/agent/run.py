"""Run aggregate state and deterministic execution limits."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class RunStatus(StrEnum):
    CREATED = "created"
    QUEUED = "queued"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    WAITING_INPUT = "waiting_input"
    CANCELLING = "cancelling"
    CANCELLED = "cancelled"
    COMPLETED = "completed"
    FAILED = "failed"


class RunPhase(StrEnum):
    WAITING_MODEL = "waiting_model"
    STREAMING_ANSWER = "streaming_answer"
    PREPARING_TOOL_CALL = "preparing_tool_call"
    EXECUTING_TOOL = "executing_tool"
    WAITING_APPROVAL = "waiting_approval"
    FINALIZING = "finalizing"


TERMINAL_RUN_STATUSES = frozenset(
    {RunStatus.CANCELLED, RunStatus.COMPLETED, RunStatus.FAILED}
)


class RunLimits(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    # Turn, tool, repair and prompt limits belong to the historical Python loop.
    # Pi owns those policies and never consumes these fields.
    max_turns: int = Field(default=24, ge=1, le=100)
    max_tool_invocations: int = Field(default=48, ge=1, le=200)
    max_repair_attempts: int = Field(default=4, ge=0, le=20)
    max_provider_retries: int = Field(default=2, ge=0, le=10)
    max_recovery_attempts: int = Field(default=3, ge=0, le=10)
    max_stalled_turns: int = Field(default=2, ge=1, le=10)
    finalization_turn_reserve: int = Field(default=3, ge=0, le=20)
    finalization_tool_reserve: int = Field(default=6, ge=0, le=40)
    timeout_seconds: int | None = Field(default=None, gt=0)
    model_turn_timeout_seconds: int = Field(default=180, ge=10, le=900)
    model_request_timeout_seconds: int = Field(default=60, ge=1, le=300)
    model_first_event_timeout_seconds: int = Field(default=30, ge=1, le=300)
    model_stream_idle_timeout_seconds: int = Field(default=60, ge=1, le=300)
    max_prompt_tokens: int = Field(default=65_536, ge=1_024, le=1_000_000)
    token_budget: int | None = Field(default=None, ge=1)
    cost_budget_usd: float | None = Field(default=None, gt=0)

    @property
    def effective_finalization_turn_reserve(self) -> int:
        return min(self.finalization_turn_reserve, max(0, self.max_turns - 2))

    @property
    def effective_finalization_tool_reserve(self) -> int:
        return min(
            self.finalization_tool_reserve,
            max(0, self.max_tool_invocations - 2),
        )


class RunConflict(RuntimeError):
    pass


class SessionLeaseConflict(RunConflict):
    pass
