"""Attachment tools and read-only Dock preview for flat files."""
from __future__ import annotations

from dbfox_dlc_api import (
    ATTACHMENT_RESOURCE_KIND, ArtifactDraft, ArtifactVisibility, BaseTool,
    DlcOperationError, DlcOperationSpec, ToolExecutionSpec, ToolInputError,
    ToolObservationProjection, ToolOutcome, ToolPolicy, ToolPresentation,
    ToolResourceRequirement, ToolSemanticSpec,
)

from .contracts import TABULAR_FILE_ARTIFACT_TYPE
from .tabular_file import TabularFileInspection, TabularFileService
from .workbook_tools import AttachmentToolInput, PreparedFileDataset, resolve_run_attachment
from .workbook_view import AttachmentViewInput, resolve_session_attachment

_ATTACHMENT_REQUIRED = (ToolResourceRequirement(kind=ATTACHMENT_RESOURCE_KIND, selector_field="attachment_id"),)


class TabularFileInspectTool(BaseTool[AttachmentToolInput, TabularFileInspection]):
    name = "tabular_file_inspect"
    group = "query"
    description = (
        "Inspect column names, types and a bounded, redacted sample of an authorized CSV, JSON, JSONL "
        "or Parquet attachment. XLSX uses workbook_inspect. CSV fields retain their original text. "
        "Samples never establish totals. Prepare the exact attachment before SQL analysis."
    )
    input_model = AttachmentToolInput
    output_model = TabularFileInspection
    policy = ToolPolicy(risk_level="safe")
    execution = ToolExecutionSpec(
        backend="isolated_process", timeout_seconds=30, recovery="retry_safe",
        capabilities=("filesystem_read",), max_output_bytes=32_768, required_resources=_ATTACHMENT_REQUIRED,
    )
    presentation = ToolPresentation(title="检视表格文件", category="explore")
    semantics = ToolSemanticSpec(produces=("dbfox.data.tabular_file_structure",))

    def __init__(self, service: TabularFileService):
        self.service = service

    def run(self, tool_input, context):
        source = resolve_run_attachment(context, tool_input.attachment_id)
        return self.service.inspect(source, cancelled=context.is_cancelled)

    def project_observation(self, *, status, output, artifacts):
        if status != "success":
            return ToolObservationProjection(summary="表格文件检视未完成。")
        return ToolObservationProjection(
            summary="已读取字段与有界样本。准备数据集后可执行只读 SQL。",
            facts={key: output[key] for key in ("source", "column_count", "truncated", "capabilities")},
            provider_payload=output,
        )


class TabularFilePrepareTool(BaseTool[AttachmentToolInput, PreparedFileDataset]):
    name = "tabular_file_prepare"
    group = "query"
    description = (
        "Prepare one authorized flat CSV, JSON, JSONL or Parquet attachment as an immutable "
        "conversation-scoped DuckDB dataset. Query it via sql_validate and sql_execute_readonly. "
        "CSV preserves text, including leading zeros. Cast selected fields to a confirmed analytical type in SQL."
    )
    input_model = AttachmentToolInput
    output_model = PreparedFileDataset
    policy = ToolPolicy(risk_level="safe")
    execution = ToolExecutionSpec(
        backend="isolated_process", timeout_seconds=30, recovery="retry_safe",
        capabilities=("filesystem_read", "filesystem_write"),
        max_output_bytes=65_536, required_resources=_ATTACHMENT_REQUIRED,
    )
    presentation = ToolPresentation(title="准备表格数据集", category="query")
    semantics = ToolSemanticSpec(produces=("dbfox.data.dataset",))

    def __init__(self, service: TabularFileService):
        self.service = service

    def run(self, tool_input, context):
        source = resolve_run_attachment(context, tool_input.attachment_id)
        handle = self.service.prepare(source, cancelled=context.is_cancelled)
        output = PreparedFileDataset(
            database_id=handle.id, resource_version=handle.scope_version, row_count=handle.row_count,
            columns=handle.columns, source=handle.source,
        )
        return ToolOutcome(output=output, artifacts=(ArtifactDraft(
            key="tabular_file", type=TABULAR_FILE_ARTIFACT_TYPE, title="表格分析来源",
            summary=f"已准备 {handle.row_count} 条明细", visibility=ArtifactVisibility.SUPPORTING,
            payload=output.model_dump(mode="json"),
            resource_refs=tuple(ref for ref in context.scopes(ATTACHMENT_RESOURCE_KIND) if ref.id == source.id),
        ),))

    def project_observation(self, *, status, output, artifacts):
        if status != "success":
            return ToolObservationProjection(summary="表格文件准备未完成。")
        return ToolObservationProjection(
            summary=f"已准备 {output['row_count']} 条明细。请使用经过校验的 SQL 计算。",
            facts={key: output[key] for key in ("database_id", "resource_version", "table", "row_count", "source")},
            provider_payload=output,
        )


def register_tabular_file(host, store) -> None:
    service = TabularFileService(store)
    host.tools.register(TabularFileInspectTool(service))
    host.tools.register(TabularFilePrepareTool(service))
    host.artifacts.register(TABULAR_FILE_ARTIFACT_TYPE, 1, PreparedFileDataset)

    def preview(data, context):
        source = resolve_session_attachment(data, context, error_code="TABULAR_FILE_UNAVAILABLE")
        try:
            return service.inspect(source)
        except ToolInputError as exc:
            raise DlcOperationError(code="TABULAR_FILE_UNAVAILABLE", message=str(exc), status_code=409) from None

    host.operations.register(DlcOperationSpec(
        name="tabular_files.preview", input_model=AttachmentViewInput,
        output_model=TabularFileInspection, handler=preview, scope="session",
        capabilities=("filesystem_read",), max_output_bytes=32_768,
    ))
