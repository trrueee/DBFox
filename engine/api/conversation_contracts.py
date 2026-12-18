from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from engine.agent.answer_requirements import AnswerRequirements
from engine.agent.resource_refs import MAX_INPUT_RESOURCE_REFS, RequestedResourceRef
from engine.agent.references import (
    MAX_INPUT_REFERENCES,
    ConversationInputReference,
)
from engine.agent.session import DeliveryMode


class ConversationCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    project_id: str
    title: str | None = None
    resource_intents: list[RequestedResourceRef] = Field(
        default_factory=list,
        max_length=MAX_INPUT_RESOURCE_REFS,
    )


class ConversationPatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str | None = None
    resource_intents: list[RequestedResourceRef] | None = Field(
        default=None,
        max_length=MAX_INPUT_RESOURCE_REFS,
    )
    archived: bool | None = None


class ConversationInputRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    content: str = Field(min_length=1, max_length=20_000)
    idempotency_key: str = Field(min_length=8, max_length=256)
    delivery_mode: DeliveryMode = DeliveryMode.QUEUE
    requested_resources: list[RequestedResourceRef] | None = Field(
        default=None,
        max_length=MAX_INPUT_RESOURCE_REFS,
    )
    selected_artifact_ids: list[str] = Field(default_factory=list, max_length=20)
    references: list[ConversationInputReference] = Field(
        default_factory=list,
        max_length=MAX_INPUT_REFERENCES,
    )
    workspace_context: dict[str, object] = Field(default_factory=dict)
    llm_credential_id: str | None = Field(default=None, min_length=1, max_length=256)
    api_base: str | None = Field(default=None, max_length=2048)
    model_name: str | None = Field(default=None, max_length=256)
    provider: Literal["openai-responses", "openai-chat"] | None = None
    pi_provider: str | None = Field(default=None, min_length=1, max_length=256)
    branch_from_run_id: str | None = Field(default=None, min_length=1, max_length=256)
    thinking_level: Literal["off", "minimal", "low", "medium", "high", "xhigh", "max"] | None = None
    answer_requirements: AnswerRequirements | None = None


class ArtifactSelectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    artifact_id: str = Field(min_length=1, max_length=256)


class ApprovalResolutionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=0)
    decision: str = Field(pattern="^(approve|reject)$")
    note: str | None = Field(default=None, max_length=2_000)


class QuestionResolutionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    expected_version: int = Field(ge=0)
    selected_value: str | None = Field(default=None, max_length=500)
    text: str | None = Field(default=None, max_length=20_000)
