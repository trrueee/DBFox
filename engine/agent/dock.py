"""Canonical Agent Dock contracts for durable, AI-driven workspace surfaces."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

DockSurfaceKind = Literal["artifacts", "artifact", "browser", "computer", "execution"]


class DockSurfaceProjection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    surface_key: str = Field(min_length=1, max_length=256)
    kind: DockSurfaceKind
    title: str = Field(min_length=1, max_length=500)
    target_id: str | None = None
    target_url: str | None = None
    state: dict[str, Any] = Field(default_factory=dict)
    is_pinned: bool = False
    is_preview: bool = False
    order_index: int = 0
    version: int = 1


class DockStateProjection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    active_surface_key: str | None = None
    surfaces: list[DockSurfaceProjection] = Field(default_factory=list)


class DockMutationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["focus", "close", "pin", "unpin", "update_state", "present"]
    surface_key: str = Field(min_length=1, max_length=256)
    kind: DockSurfaceKind | None = None
    title: str | None = None
    target_id: str | None = None
    target_url: str | None = None
    state: dict[str, Any] | None = None
    preview: bool = False
    focus: bool = True
