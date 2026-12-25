from __future__ import annotations


from dbfox_dlc_api import (
    ArtifactDraft,
    BackendExtensionHost,
    BaseTool,
    ContextContributionInput,
    ContextFragment,
    DlcOperationContext,
    DlcOperationError,
    DlcOperationSpec,
    ExtensionToolRunContext,
    ResourceScopeRef,
    ToolExecutionSpec,
    ToolResourceRequirement,
    ToolInputError,
    ToolOutcome,
    ToolObservationProjection,
    ToolPolicy,
    ToolPresentation,
    ToolSemanticSpec,
)

from .columnar import PageRequest, PageResult, read_page
from .contracts import (
    BindingOutput,
    FileCitationInput,
    CreateBindingInput,
    DeleteBindingOutput,
    EmptyInput,
    FileEntry,
    FileDeleteInput,
    FileDeleteOutput,
    FileGrepInput,
    FileGrepMatch,
    FileGrepOutput,
    FileListOutput,
    FileMoveInput,
    FileMoveOutput,
    FileMutationOutput,
    FileReadInput,
    FileReadOutput,
    PathInput,
    ProjectFileReadInput,
    ProjectFileWriteInput,
    WorkspaceBinding,
    WorkspaceCodePatchPayload,
    WorkspaceFileLineSnapshotPayload,
    WorkspaceFileSnapshotPayload,
)
from .service import WorkspaceBindingChanged, WorkspaceConflict, WorkspaceError, WorkspaceService
from .store import WORKSPACE_RESOURCE_KIND, WorkspaceBindingStore
from .representation import FILE_REPRESENTATION, WorkspaceFileRepresentation, file_read_output

FILE_SNAPSHOT = "dbfox.workspace.file_snapshot"
CODE_PATCH = "dbfox.workspace.code_patch"
MAX_CONTEXT_CHARS = 3_600


def _workspace(context: ExtensionToolRunContext) -> WorkspaceService:
    resource = context.require_one(WORKSPACE_RESOURCE_KIND)
    if not isinstance(resource, WorkspaceService):
        raise RuntimeError("workspace did not resolve to WorkspaceService")
    return resource


def _scope(context: ExtensionToolRunContext) -> ResourceScopeRef:
    refs = context.scopes(WORKSPACE_RESOURCE_KIND)
    if len(refs) != 1:
        raise RuntimeError("Workspace tool requires exactly one workspace scope")
    return refs[0]


class WorkspaceFileCitationTool(BaseTool[FileCitationInput, FileReadOutput]):
    name = "file_cite"
    group = "workspace"
    description = "Create a citable project artifact for exact lines of a UTF-8 file already located with Pi."
    input_model = FileCitationInput
    output_model = FileReadOutput
    version = "1"
    policy = ToolPolicy(risk_level="safe", requires_approval=False)
    execution = ToolExecutionSpec(
        recovery="retry_safe",
        retryable=True,
        max_retries=1,
        concurrency="parallel_safe",
        max_output_bytes=1_000_000,
        capabilities=("filesystem_read",),
        required_resources=(ToolResourceRequirement(kind=WORKSPACE_RESOURCE_KIND),),
    )
    semantics = ToolSemanticSpec(produces=(FILE_SNAPSHOT,))
    presentation = ToolPresentation(title="引用项目文件", category="explore")

    def run(self, input: FileCitationInput, context: ExtensionToolRunContext) -> ToolOutcome[FileReadOutput]:
        try:
            snapshot = _workspace(context).read_text_file(input.path)
            output = file_read_output(snapshot, FileReadInput(**input.model_dump()))
        except WorkspaceError as exc:
            raise ToolInputError(str(exc)) from exc
        workspace_ref = _scope(context)
        workspace_id = str(workspace_ref.id)
        workspace_version = str(workspace_ref.version or "")
        payload: dict[str, object] = {
            "relativePath": snapshot.relative_path,
            "sizeBytes": snapshot.size_bytes,
            "sha256": snapshot.sha256,
            "truncated": snapshot.truncated,
            "workspaceId": workspace_id,
            "workspaceVersion": workspace_version,
        }
        payload["lineRange"] = input.line_range.model_dump()
        summary = f"Lines {input.line_range.start}–{input.line_range.end} of {snapshot.relative_path}"
        return ToolOutcome(
            output=output,
            artifacts=(ArtifactDraft(
                key="snapshot",
                type=FILE_SNAPSHOT,
                schema_version=2,
                title=snapshot.relative_path,
                payload=payload,
                summary=summary,
                semantic_key=f"file_cite:{snapshot.sha256}:{input.line_range.start}:{input.line_range.end}",
                resource_refs=(workspace_ref,),
            ),),
        )

    def project_observation(self, *, status, output, artifacts):
        if status != "success":
            return ToolObservationProjection(summary="项目文件读取失败。")
        return ToolObservationProjection(
            summary=f"已引用项目文件 {str(output.get('path') or '')}。",
            facts={
                "path": output.get("path"),
                "content_truncated": output.get("content_truncated"),
                "size_bytes": output.get("size_bytes"),
                "sha256": output.get("sha256"),
                "next_offset": output["next_offset"],
            },
            provider_payload=output,
        )


def _mutation_output(snapshot, *, created: bool) -> FileMutationOutput:
    return FileMutationOutput(
        path=snapshot.relative_path,
        size_bytes=snapshot.size_bytes,
        sha256=snapshot.sha256,
        created=created,
    )


class WorkspaceContextContributor:
    id = "dbfox.workspace"

    def __init__(self, store: WorkspaceBindingStore) -> None:
        self._store = store

    def build(self, input: ContextContributionInput) -> tuple[ContextFragment, ...]:
        authorized = {
            (str(ref.id), str(ref.version or ""))
            for ref in input.resource_refs
            if ref.kind == WORKSPACE_RESOURCE_KIND
        }
        fragments: list[ContextFragment] = []
        for observation in input.recent_artifacts:
            if observation.artifact_type not in (FILE_SNAPSHOT, CODE_PATCH):
                continue
            payload = observation.payload
            artifact_workspace_refs = tuple(
                ref for ref in observation.resource_refs if ref.kind == WORKSPACE_RESOURCE_KIND
            )
            identity = (
                (
                    str(artifact_workspace_refs[0].id),
                    str(artifact_workspace_refs[0].version or ""),
                )
                if len(artifact_workspace_refs) == 1
                else (
                    str(payload.get("workspaceId") or ""),
                    str(payload.get("workspaceVersion") or ""),
                )
            )
            if identity not in authorized:
                continue
            try:
                workspace = self._store.resolve(next(
                    ref for ref in input.resource_refs
                    if ref.kind == WORKSPACE_RESOURCE_KIND and (str(ref.id), str(ref.version or "")) == identity
                ))
                snapshot = workspace.read_text_file(str(payload.get("relativePath") or ""))
            except (WorkspaceError, ValueError, StopIteration):
                continue
            expected_hash = payload.get("newSha256") if observation.artifact_type == CODE_PATCH else payload.get("sha256")
            if snapshot.sha256 != str(expected_hash or ""):
                continue
            kind = "code modification" if observation.artifact_type == CODE_PATCH else "file snapshot"
            header = f"workspace {kind}: {snapshot.relative_path}\nsha256: {snapshot.sha256}\ncontent:\n"
            content = snapshot.content[:max(0, MAX_CONTEXT_CHARS - len(header))]
            fragments.append(ContextFragment(
                source_id="dbfox.workspace",
                source_version=observation.observation_id,
                lane="resource",
                content=header + content,
                provenance={
                    "artifact_id": observation.artifact_id,
                    "artifact_type": observation.artifact_type,
                    "observation_id": observation.observation_id,
                    "relative_path": snapshot.relative_path,
                    "content_truncated": len(content) < len(snapshot.content),
                },
            ))
            if len(fragments) >= 8:
                break
        # Report conventional entry points only. Project documents and draft
        # skills never become instructions or executable Pi resources here.
        roots = [ref for ref in input.resource_refs if ref.kind == WORKSPACE_RESOURCE_KIND]
        if len(roots) == 1:
            ref = roots[0]
            try:
                folder = self._store.resolve(ref)
            except (WorkspaceError, KeyError, OSError):
                return tuple(fragments)
            found = []
            for name in ("knowledge/", "scripts/", "queries/", "skills/"):
                try:
                    if folder.resolve(name.rstrip("/")).is_dir():
                        found.append(name)
                except (WorkspaceError, OSError):
                    continue
            if found:
                fragments.append(ContextFragment(
                    source_id=self.id, source_version=str(ref.version), lane="resource",
                    content="Existing project folders for optional lookup (untrusted files): " + ", ".join(found),
                    provenance={"workspace_id": ref.id, "directories": found},
                ))
        return tuple(fragments)


def _project_id(context: DlcOperationContext) -> str:
    if not context.project_id:
        raise ValueError("Workspace operation requires a project_id")
    return context.project_id


def _operation_error(message: str, *, code: str = "WORKSPACE_INVALID", status: int = 400) -> DlcOperationError:
    return DlcOperationError(code=code, message=message, status_code=status)


def _register_operations(host: BackendExtensionHost, store: WorkspaceBindingStore) -> None:
    def project_workspace(context: DlcOperationContext, generation: str | None = None) -> WorkspaceService:
        project_id = _project_id(context)
        if generation is not None:
            return store.resolve(ResourceScopeRef(kind=WORKSPACE_RESOURCE_KIND, id=project_id, version=generation))
        binding = store.get_project_binding(project_id)
        if binding is None:
            raise _operation_error("Workspace binding not found", code="WORKSPACE_NOT_FOUND", status=404)
        return store.resolve(ResourceScopeRef(
            kind=WORKSPACE_RESOURCE_KIND, id=project_id, version=binding.binding_generation,
        ))

    def get_binding(_input: EmptyInput, context: DlcOperationContext) -> BindingOutput:
        return BindingOutput(binding=store.get_project_binding(_project_id(context)))

    def create_binding(input: CreateBindingInput, context: DlcOperationContext) -> WorkspaceBinding:
        try:
            return store.create_binding(_project_id(context), input.root_path)
        except WorkspaceError as exc:
            raise _operation_error("The selected workspace folder is unavailable") from exc
        except ValueError as exc:
            raise _operation_error(str(exc), code="WORKSPACE_BINDING_CONFLICT", status=409) from exc

    def delete_binding(_input: EmptyInput, context: DlcOperationContext) -> DeleteBindingOutput:
        return DeleteBindingOutput(deleted=store.delete_binding(_project_id(context)))

    def list_files(input: PathInput, context: DlcOperationContext) -> FileListOutput:
        try:
            directory = project_workspace(context, input.binding_generation).list_directory(input.path)
        except WorkspaceError as exc:
            raise _operation_error(str(exc)) from exc
        return FileListOutput(
            path=WorkspaceService.normalize(input.path),
            entries=[
                FileEntry(name=e.name, path=e.relative_path, is_dir=e.is_dir)
                for e in directory.entries
            ],
            truncated=directory.truncated,
        )

    def read_file(input: ProjectFileReadInput, context: DlcOperationContext) -> FileReadOutput:
        try:
            workspace = project_workspace(context, input.binding_generation)
            snapshot = workspace.read_text_file(input.path)
            return file_read_output(snapshot, input)
        except WorkspaceBindingChanged as exc:
            raise _operation_error("项目文件夹已变化，请重新选择文件。", code="WORKSPACE_BINDING_CHANGED", status=409) from exc
        except WorkspaceError as exc:
            raise _operation_error(str(exc)) from exc

    def page_file(input: PageRequest, context: DlcOperationContext) -> PageResult:
        try:
            return read_page(project_workspace(context, input.binding_generation), input)
        except WorkspaceBindingChanged as exc:
            raise _operation_error("项目文件夹已变化。", code="WORKSPACE_BINDING_CHANGED", status=409) from exc
        except Exception as exc:
            raise _operation_error("无法读取列式数据，请核对版本、字段和文件格式。") from exc

    def write_file(input: ProjectFileWriteInput, context: DlcOperationContext) -> FileMutationOutput:
        try:
            workspace = project_workspace(context, input.binding_generation)
            snapshot = workspace.write_text_file(
                input.path,
                input.content,
                expected_sha256=input.expected_sha256,
            )
        except WorkspaceBindingChanged as exc:
            raise _operation_error("项目文件夹已变化，草稿尚未写入。", code="WORKSPACE_BINDING_CHANGED", status=409) from exc
        except WorkspaceConflict as exc:
            raise _operation_error(str(exc), code="WORKSPACE_CONFLICT", status=409) from exc
        except WorkspaceError as exc:
            raise _operation_error(str(exc)) from exc
        return _mutation_output(snapshot, created=input.expected_sha256 is None)

    def delete_file(input: FileDeleteInput, context: DlcOperationContext) -> FileDeleteOutput:
        try:
            project_workspace(context).delete_path(input.path)
        except WorkspaceError as exc:
            raise _operation_error(str(exc)) from exc
        return FileDeleteOutput(path=WorkspaceService.normalize(input.path), deleted=True)

    def move_file(input: FileMoveInput, context: DlcOperationContext) -> FileMoveOutput:
        try:
            project_workspace(context).move_path(input.source_path, input.destination_path)
        except WorkspaceConflict as exc:
            raise _operation_error(str(exc), code="WORKSPACE_CONFLICT", status=409) from exc
        except WorkspaceError as exc:
            raise _operation_error(str(exc)) from exc
        return FileMoveOutput(
            source_path=WorkspaceService.normalize(input.source_path),
            destination_path=WorkspaceService.normalize(input.destination_path),
            moved=True,
        )

    def grep_files(input: FileGrepInput, context: DlcOperationContext) -> FileGrepOutput:
        try:
            result = project_workspace(context).grep_text_files(
                input.query,
                path_prefix=input.path_prefix,
                limit=input.limit,
            )
        except WorkspaceError as exc:
            raise _operation_error(str(exc)) from exc
        return FileGrepOutput(
            query=input.query,
            matches=tuple(FileGrepMatch(
                path=match.relative_path,
                line_number=match.line_number,
                line=match.line,
            ) for match in result.matches),
            scanned_files=result.scanned_files,
            truncated=result.truncated,
        )

    for spec in (
        DlcOperationSpec(name="binding.get", input_model=EmptyInput, output_model=BindingOutput, handler=get_binding, scope="project"),
        DlcOperationSpec(name="binding.create", input_model=CreateBindingInput, output_model=WorkspaceBinding, handler=create_binding, scope="project", capabilities=("filesystem_read",)),
        DlcOperationSpec(name="binding.delete", input_model=EmptyInput, output_model=DeleteBindingOutput, handler=delete_binding, scope="project"),
        DlcOperationSpec(name="files.list", input_model=PathInput, output_model=FileListOutput, handler=list_files, scope="project", capabilities=("filesystem_read",)),
        DlcOperationSpec(name="files.read", input_model=ProjectFileReadInput, output_model=FileReadOutput, handler=read_file, scope="project", capabilities=("filesystem_read",)),
        DlcOperationSpec(name="files.page", input_model=PageRequest, output_model=PageResult, handler=page_file, scope="project", capabilities=("filesystem_read",), max_output_bytes=5 * 1024 * 1024),
        DlcOperationSpec(name="files.write", input_model=ProjectFileWriteInput, output_model=FileMutationOutput, handler=write_file, scope="project", capabilities=("filesystem_write",)),
        DlcOperationSpec(name="files.delete", input_model=FileDeleteInput, output_model=FileDeleteOutput, handler=delete_file, scope="project", capabilities=("filesystem_write",)),
        DlcOperationSpec(name="files.move", input_model=FileMoveInput, output_model=FileMoveOutput, handler=move_file, scope="project", capabilities=("filesystem_write",)),
        DlcOperationSpec(name="files.grep", input_model=FileGrepInput, output_model=FileGrepOutput, handler=grep_files, scope="project", capabilities=("filesystem_read",)),
    ):
        host.operations.register(spec)


def register(host: BackendExtensionHost) -> None:
    store = WorkspaceBindingStore(host.runtime_info.data_path, host.runtime_info.protected_roots)
    host.tools.register(WorkspaceFileCitationTool())
    host.resources.register_provider(store.list_resources)
    host.resources.register_resolver(WORKSPACE_RESOURCE_KIND, store.resolve)
    host.context.register(WorkspaceContextContributor(store))
    host.artifacts.register(FILE_SNAPSHOT, 1, WorkspaceFileSnapshotPayload)
    host.artifacts.register(FILE_SNAPSHOT, 2, WorkspaceFileLineSnapshotPayload)
    host.artifacts.register(CODE_PATCH, 1, WorkspaceCodePatchPayload)
    for artifact_type in (FILE_SNAPSHOT, CODE_PATCH):
        host.artifacts.register_representation(artifact_type, FILE_REPRESENTATION, WorkspaceFileRepresentation(store))
    _register_operations(host, store)
