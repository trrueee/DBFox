"""Host presentation and durable Agent Dock tools."""

from __future__ import annotations

from typing import Literal

from pydantic import AnyHttpUrl, Field, field_validator
from sqlalchemy.orm import sessionmaker

from engine.agent.artifact import ArtifactVisibility
from engine.agent.dock import DOCK_RESOURCE_PREFIX, DockResourceTarget, DockSurfaceKind, WORKSPACE_ROOT_KIND
from engine.agent.repositories.dock import DockSurfaceRepository
from engine.errors import ToolInputError
from engine.models import AgentSession
from engine.tools.runtime import (
    BaseTool, ToolExecutionSpec, ToolObservationProjection, ToolPolicy,
    ToolPresentation, ToolResourceRequirement, ToolRunContext, ToolSemanticSpec,
)
from engine.tools.runtime.base import ToolInputModel, ToolOutputModel
from engine.workbench_presentations import WorkbenchPresentationBroker, WorkbenchPresentationOutcome


def _persist_dock_present(
    context: ToolRunContext,
    *,
    session_id: str,
    surface_key: str,
    kind: DockSurfaceKind,
    title: str,
    target_id: str | None = None,
    target_url: str | None = None,
    resource_target: DockResourceTarget | None = None,
    preview: bool = False,
    focus: bool = True,
) -> bool:
    factory = sessionmaker(bind=context.require_metadata().get_bind(), expire_on_commit=False)
    request = context.request
    run_id = str(getattr(request, "run_id", "") or "") or None
    turn_id = str(getattr(request, "turn_id", "") or "") or None
    with factory() as db:
        _, focused = DockSurfaceRepository(db).present_surface(
            session_id,
            surface_key=surface_key,
            kind=kind,
            title=title,
            target_id=target_id,
            target_url=target_url,
            resource_target=resource_target,
            preview=preview,
            focus=focus,
            run_id=run_id,
            turn_id=turn_id,
        )
        db.commit()
    DockSurfaceRepository.notify_committed(session_id)
    return focused


class OpenArtifactInput(ToolInputModel):
    artifact_id: str = Field(
        min_length=1, max_length=128,
        description=(
            "Exact Artifact ID from an observed tool result, never a file name or path. "
            "To present a project file, first use its owning file capability to read it and obtain an Artifact."
        ),
    )


class OpenArtifactOutput(ToolOutputModel):
    outcome: WorkbenchPresentationOutcome
    referenced_artifact_ids: tuple[str, ...]


class OpenArtifactTool(BaseTool[OpenArtifactInput, OpenArtifactOutput]):
    name = "workbench_open_artifact"
    group = "conversation"
    description = (
        "Present an authorized Artifact in the current Dock when the user asks to view a result. "
        "Use an exact observed Artifact ID. A project file name is not an Artifact ID; "
        "read the file through its owning capability first to obtain one. "
        "The Artifact must be available to this Run. 'opened' means the active Workbench "
        "applied the tab selection, while 'unconfirmed' means no UI receipt arrived. "
        "Do not retry an unconfirmed presentation; the user can open the Artifact from the conversation."
    )
    input_model = OpenArtifactInput
    output_model = OpenArtifactOutput
    execution = ToolExecutionSpec(timeout_seconds=7, capabilities=("metadata_read",))
    policy = ToolPolicy(risk_level="safe")
    semantics = ToolSemanticSpec(publishes_artifact_references=True, contributes_progress=False)
    presentation = ToolPresentation(title="在 Dock 打开工件", category="explore")

    def __init__(self, broker: WorkbenchPresentationBroker) -> None:
        self._broker = broker

    def cancel(self, invocation_id: str) -> None:
        self._broker.cancel(invocation_id)

    def run(self, tool_input: OpenArtifactInput, context: ToolRunContext) -> OpenArtifactOutput:
        try:
            artifact = context.artifact(tool_input.artifact_id)
        except RuntimeError as error:
            raise ToolInputError(
                "The supplied Artifact reference is unavailable in this Run. "
                "This does not establish whether a project file exists. "
                "Use an exact observed Artifact ID; for a file name or path, use the owning "
                "file capability to locate/read the file and obtain an Artifact before presenting it."
            ) from error
        session_id = context.require_request().session_id
        session = context.require_metadata().get(AgentSession, session_id)
        if (artifact.visibility is ArtifactVisibility.INTERNAL or artifact.session_id != session_id
            or session is None or session.deleted_at is not None or not session.project_id):
            raise ToolInputError("The Artifact cannot be opened in this Workbench.")
        _persist_dock_present(
            context,
            session_id=session_id,
            surface_key=f"artifact:{artifact.id}",
            kind="artifact",
            title=artifact.title,
            target_id=artifact.id,
            preview=False,
            focus=True,
        )
        outcome = self._broker.present(
            artifact_id=artifact.id,
            conversation_id=session_id,
            title=artifact.title,
            invocation_id=context.invocation_id,
            project_id=str(session.project_id),
            cancelled=context.is_cancelled,
            deadline=context.deadline,
        )
        return OpenArtifactOutput(outcome=outcome, referenced_artifact_ids=(artifact.id,))

    def project_observation(self, *, status, output, artifacts):
        if status != "success":
            return ToolObservationProjection(summary="无法请求打开工件。")
        summary = {
            "opened": "已在当前 Dock 打开工件。",
            "not_opened": "工作台未应用打开请求。",
            "unconfirmed": "工作台未确认打开结果。",
        }[output["outcome"]]
        return ToolObservationProjection(summary=summary, facts=output)


class OpenUrlInput(ToolInputModel):
    url: AnyHttpUrl = Field(max_length=4096, description="HTTP(S) webpage or running localhost development server; never a file path.")

    @field_validator("url")
    @classmethod
    def reject_credentials(cls, value: AnyHttpUrl) -> AnyHttpUrl:
        if value.username or value.password:
            raise ValueError("Webpage URLs cannot contain credentials")
        return value


class OpenUrlOutput(ToolOutputModel):
    outcome: WorkbenchPresentationOutcome


class OpenUrlTool(BaseTool[OpenUrlInput, OpenUrlOutput]):
    name = "workbench_open_url"
    group = "conversation"
    description = (
        "Open an HTTP(S) webpage or a running localhost development server in the current Dock. "
        "This makes network requests and requires approval. It does not start a server, read the page, "
        "verify its content, or grant computer-control permission. 'opened' confirms only tab selection, "
        "not page loading or task verification. Never retry an unconfirmed presentation automatically. "
        "For an HTML project file, read it and use workbench_open_artifact instead."
    )
    input_model = OpenUrlInput
    output_model = OpenUrlOutput
    execution = ToolExecutionSpec(timeout_seconds=7, capabilities=("metadata_read",))
    policy = ToolPolicy(requires_approval=True)
    semantics = ToolSemanticSpec(contributes_progress=False)
    presentation = ToolPresentation(title="在 Dock 打开网页", category="explore")

    def __init__(self, broker: WorkbenchPresentationBroker) -> None:
        self._broker = broker

    def cancel(self, invocation_id: str) -> None:
        self._broker.cancel(invocation_id)

    def run(self, tool_input: OpenUrlInput, context: ToolRunContext) -> OpenUrlOutput:
        session_id = context.require_request().session_id
        session = context.require_metadata().get(AgentSession, session_id)
        if session is None or session.deleted_at is not None or not session.project_id:
            raise ToolInputError("The webpage cannot be opened in this Workbench.")
        _persist_dock_present(
            context,
            session_id=session_id,
            surface_key=f"browser:{tool_input.url.host or 'page'}",
            kind="browser",
            title=tool_input.url.host or "网页",
            target_url=str(tool_input.url),
            preview=False,
            focus=True,
        )
        return OpenUrlOutput(outcome=self._broker.present(
            invocation_id=context.invocation_id, conversation_id=session_id,
            project_id=str(session.project_id), title=tool_input.url.host or "网页", url=tool_input.url,
            cancelled=context.is_cancelled, deadline=context.deadline,
        ))

    def project_observation(self, *, status, output, artifacts):
        if status != "success":
            return ToolObservationProjection(summary="无法请求打开网页。")
        summary = {"opened": "Dock 已选择网页标签；页面加载和结果尚未验证。",
                   "not_opened": "工作台未应用网页打开请求。",
                   "unconfirmed": "工作台未确认网页打开结果。"}[output["outcome"]]
        return ToolObservationProjection(summary=summary, facts=output)



class DockPresentInput(ToolInputModel):
    kind: Literal["artifacts", "artifact", "execution", "computer"]
    surface_key: str = Field(min_length=1, max_length=256)
    title: str = Field(min_length=1, max_length=200)
    target_id: str | None = Field(default=None, max_length=128)
    preview: bool = Field(default=False, description="Reuse an unpinned preview slot of the same kind instead of creating a new tab.")
    focus: bool = Field(default=True, description="Bring this surface to the front unless the user pinned another tab.")


class DockPresentOutput(ToolOutputModel):
    surface_key: str
    focused: bool


class OpenProjectFileInput(ToolInputModel):
    path: str = Field(min_length=1, max_length=512, description="Canonical relative file path from the user's reference or Workspace file_search.")


class OpenProjectFileTool(BaseTool[OpenProjectFileInput, DockPresentOutput]):
    name = "workbench_open_project_file"
    group = "conversation"
    description = (
        "Present an existing file from this Run's authorized project folder in the current conversation Dock. "
        "Use a path relative to that folder. Open a project file directly without creating an Artifact. "
        "The preview persists across reconnects and preserves the active pinned tab. "
        "The result describes saved tab state. It does not confirm that the UI rendered the file."
    )
    input_model = OpenProjectFileInput
    output_model = DockPresentOutput
    execution = ToolExecutionSpec(
        timeout_seconds=5,
        capabilities=("metadata_write", "filesystem_read"),
        required_resources=(ToolResourceRequirement(kind=WORKSPACE_ROOT_KIND),),
    )
    policy = ToolPolicy(risk_level="safe")
    semantics = ToolSemanticSpec(contributes_progress=False)
    presentation = ToolPresentation(title="在工作台打开项目文件", category="explore")

    def run(self, tool_input: OpenProjectFileInput, context: ToolRunContext) -> DockPresentOutput:
        session_id = context.require_request().session_id
        ref = context.scope(WORKSPACE_ROOT_KIND)
        if ref is None:
            raise ToolInputError("This Run has no authorized Workspace folder.")
        try:
            target = DockResourceTarget.workspace_file(context.resource(ref), ref, tool_input.path)
        except (RuntimeError, ValueError, OSError) as exc:
            raise ToolInputError("Use an existing file path from the authorized project folder.") from exc

        if context.is_cancelled():
            raise ToolInputError("The file presentation was cancelled.")
        surface_key = target.surface_key()
        try:
            focused = _persist_dock_present(
                context,
                session_id=session_id,
                surface_key=surface_key,
                kind="resource",
                title=target.object.id.rsplit("/", 1)[-1],
                resource_target=target,
                preview=True,
            )
        except KeyError as exc:
            raise ToolInputError("The project file cannot be presented in this conversation.") from exc
        return DockPresentOutput(surface_key=surface_key, focused=focused)

    def project_observation(self, *, status, output, artifacts):
        if status != "success":
            return ToolObservationProjection(summary="无法在工作台打开项目文件。")
        summary = "已保存项目文件页签及焦点。" if output["focused"] else "已在后台保存项目文件页签，保留用户固定的页签。"
        return ToolObservationProjection(summary=summary, facts=output)


class DockPresentTool(BaseTool[DockPresentInput, DockPresentOutput]):
    name = "dock_present"
    group = "conversation"
    description = (
        "Present or update a durable workspace surface in the right-side Agent Dock "
        "(artifacts overview, a specific artifact, execution output, or computer workspace). "
        "Non-blocking and persisted across reconnects; respects user-pinned tabs."
    )
    input_model = DockPresentInput
    output_model = DockPresentOutput
    execution = ToolExecutionSpec(timeout_seconds=5, capabilities=("metadata_read",))
    policy = ToolPolicy(risk_level="safe")
    semantics = ToolSemanticSpec(contributes_progress=False)
    presentation = ToolPresentation(title="更新工作台视图", category="explore")

    def run(self, tool_input: DockPresentInput, context: ToolRunContext) -> DockPresentOutput:
        session_id = context.require_request().session_id
        session = context.require_metadata().get(AgentSession, session_id)
        if session is None or session.deleted_at is not None:
            raise ToolInputError("Dock surface cannot be presented in this session.")
        if tool_input.kind == "artifact":
            if not tool_input.target_id:
                raise ToolInputError("target_id (Artifact ID) is required when kind is 'artifact'.")
            try:
                artifact = context.artifact(tool_input.target_id)
            except RuntimeError as error:
                raise ToolInputError("The supplied Artifact ID is unavailable in this Run.") from error
            if artifact.visibility is ArtifactVisibility.INTERNAL or artifact.session_id != session_id:
                raise ToolInputError("The Artifact cannot be presented in this Dock.")
        focused = _persist_dock_present(
            context,
            session_id=session_id,
            surface_key=tool_input.surface_key,
            kind=tool_input.kind,
            title=tool_input.title,
            target_id=tool_input.target_id,
            preview=tool_input.preview,
            focus=tool_input.focus,
        )
        return DockPresentOutput(surface_key=tool_input.surface_key, focused=focused)

    def project_observation(self, *, status, output, artifacts):
        if status != "success":
            return ToolObservationProjection(summary="无法更新右侧 Dock 工作面。")
        msg = "已在右侧 Dock 聚焦该工作面。" if output["focused"] else "已在右侧 Dock 后台更新（保留用户当前固定标签）。"
        return ToolObservationProjection(summary=msg, facts=output)


class DockFocusInput(ToolInputModel):
    surface_key: str = Field(min_length=1, max_length=256)


class DockFocusOutput(ToolOutputModel):
    surface_key: str


class DockFocusTool(BaseTool[DockFocusInput, DockFocusOutput]):
    name = "dock_focus"
    group = "conversation"
    description = "Focus an existing surface in the right-side Agent Dock by surface_key."
    input_model = DockFocusInput
    output_model = DockFocusOutput
    execution = ToolExecutionSpec(timeout_seconds=5, capabilities=("metadata_read",))
    policy = ToolPolicy(risk_level="safe")
    semantics = ToolSemanticSpec(contributes_progress=False)
    presentation = ToolPresentation(title="切换工作台标签", category="explore")

    def run(self, tool_input: DockFocusInput, context: ToolRunContext) -> DockFocusOutput:
        if tool_input.surface_key.startswith(DOCK_RESOURCE_PREFIX):
            raise ToolInputError("Use workbench_open_project_file to focus an authorized project file.")
        session_id = context.require_request().session_id
        factory = sessionmaker(bind=context.require_metadata().get_bind(), expire_on_commit=False)
        request = context.request
        run_id = str(getattr(request, "run_id", "") or "") or None
        turn_id = str(getattr(request, "turn_id", "") or "") or None
        with factory() as db:
            try:
                DockSurfaceRepository(db).focus_surface(session_id, tool_input.surface_key, run_id=run_id, turn_id=turn_id)
            except KeyError as error:
                raise ToolInputError(str(error)) from error
            db.commit()
        DockSurfaceRepository.notify_committed(session_id)
        return DockFocusOutput(surface_key=tool_input.surface_key)

    def project_observation(self, *, status, output, artifacts):
        if status != "success":
            return ToolObservationProjection(summary="无法切换右侧 Dock 标签。")
        return ToolObservationProjection(summary="已切换右侧 Dock 激活标签。", facts=output)


class DockCloseInput(ToolInputModel):
    surface_key: str = Field(min_length=1, max_length=256)


class DockCloseOutput(ToolOutputModel):
    surface_key: str


class DockCloseTool(BaseTool[DockCloseInput, DockCloseOutput]):
    name = "dock_close"
    group = "conversation"
    description = "Close a surface in the right-side Agent Dock by surface_key."
    input_model = DockCloseInput
    output_model = DockCloseOutput
    execution = ToolExecutionSpec(timeout_seconds=5, capabilities=("metadata_read",))
    policy = ToolPolicy(risk_level="safe")
    semantics = ToolSemanticSpec(contributes_progress=False)
    presentation = ToolPresentation(title="关闭工作台标签", category="explore")

    def run(self, tool_input: DockCloseInput, context: ToolRunContext) -> DockCloseOutput:
        session_id = context.require_request().session_id
        factory = sessionmaker(bind=context.require_metadata().get_bind(), expire_on_commit=False)
        request = context.request
        run_id = str(getattr(request, "run_id", "") or "") or None
        turn_id = str(getattr(request, "turn_id", "") or "") or None
        with factory() as db:
            DockSurfaceRepository(db).close_surface(session_id, tool_input.surface_key, run_id=run_id, turn_id=turn_id)
            db.commit()
        DockSurfaceRepository.notify_committed(session_id)
        return DockCloseOutput(surface_key=tool_input.surface_key)

    def project_observation(self, *, status, output, artifacts):
        if status != "success":
            return ToolObservationProjection(summary="无法关闭右侧 Dock 标签。")
        return ToolObservationProjection(summary="已关闭右侧 Dock 标签。", facts=output)
