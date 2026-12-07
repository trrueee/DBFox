"""Canonical Agent Dock contracts for durable, AI-driven workspace surfaces."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from engine.agent.references import ReferencedObject
from engine.agent.resource_refs import RequestedResourceRef
from engine.json_codec import canonical_dumps
from engine.resource import ResourceScopeRef

DockSurfaceKind = Literal["artifacts", "artifact", "browser", "computer", "execution", "resource"]
DOCK_RESOURCE_PREFIX = "resource:"
WORKSPACE_FILE_KIND = "dbfox.workspace.file"
WORKSPACE_ROOT_KIND = "dbfox.workspace.root"


class _WorkspacePaths(Protocol):
    def normalize(self, relative_path: str) -> str: ...

    def resolve(self, relative_path: str) -> Path: ...


class DockResourceTarget(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    object: ReferencedObject
    authority: RequestedResourceRef
    locator: str | None = Field(default=None, max_length=1_000)

    @classmethod
    def workspace_file(cls, workspace: _WorkspacePaths, ref: ResourceScopeRef, path: str) -> "DockResourceTarget":
        if ref.kind != WORKSPACE_ROOT_KIND or ref.version is None:
            raise ValueError("A versioned Workspace binding is required")
        if path == "." or workspace.normalize(path) != path or not workspace.resolve(path).is_file():
            raise ValueError("An existing file with a canonical Workspace path is required")
        return cls(
            object=ReferencedObject(kind=WORKSPACE_FILE_KIND, id=path, version=ref.version),
            authority=RequestedResourceRef(kind=ref.kind, id=ref.id),
            locator=path,
        )

    def surface_key(self) -> str:
        identity = canonical_dumps(self.model_dump(mode="json"))
        return f"{DOCK_RESOURCE_PREFIX}{sha256(identity.encode('utf-8')).hexdigest()}"


class DockSurfaceProjection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    surface_key: str = Field(min_length=1, max_length=256)
    kind: DockSurfaceKind
    title: str = Field(min_length=1, max_length=500)
    target_id: str | None = None
    target_url: str | None = None
    resource_target: DockResourceTarget | None = None
    state: dict[str, Any] = Field(default_factory=dict)
    is_pinned: bool = False
    is_preview: bool = False
    order_index: int = 0
    version: int = 1


class DockStateProjection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    active_surface_key: str | None = None
    surfaces: list[DockSurfaceProjection] = Field(default_factory=list)
    cursor: int = 0


class DockMutationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["focus", "close", "pin", "unpin", "update_state", "present"]
    surface_key: str | None = Field(default=None, min_length=1, max_length=256)
    kind: DockSurfaceKind | None = None
    title: str | None = None
    target_id: str | None = None
    target_url: str | None = None
    resource_target: DockResourceTarget | None = None
    state: dict[str, Any] | None = None
    preview: bool = False
    focus: bool = True
