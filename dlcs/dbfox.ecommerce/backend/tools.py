from __future__ import annotations

import hashlib
import json

from dbfox_dlc_api import (
    ArtifactDraft, ArtifactRelationDraft, ArtifactRelationType, ArtifactRepresentationRequest,
    BaseTool, DATAFRAME_REPRESENTATION_TYPE, DataFramePage, ExtensionToolRunContext,
    ToolExecutionSpec, ToolInputError, ToolObservationProjection, ToolOutcome, ToolPolicy,
    ToolPresentation, ToolSemanticSpec,
)

from .analysis import compare
from .contracts import (
    MAX_SOURCE_ROWS, REPORT_TYPE, CompareInput, CompareOutput, SourceRead,
)


class CompareTargetsTool(BaseTool[CompareInput, CompareOutput]):
    name = "ecommerce_compare_targets"
    group = "ecommerce"
    version = "1"
    description = (
        "Compare authorized DataFrame Artifacts by product/category, at most 500 aggregated dimensions per source. "
        "Use canonical field keys, exact decimal text or integers, never binary floats. Minor units divide by 100. "
        "Scope uses inclusive-start/exclusive-end dates and currency columns, or explicit scope_basis=declared when absent; "
        "declared scope is not row-verified. Missing sides are unknown, not zero. Partial/blocked is not complete analysis. "
        "It computes gaps, not causal explanations, and does not certify upstream SQL against textual business rules."
    )
    input_model, output_model = CompareInput, CompareOutput
    policy = ToolPolicy(risk_level="safe")
    execution = ToolExecutionSpec(timeout_seconds=60, recovery="retry_safe", concurrency="parallel_safe")
    presentation = ToolPresentation(title="比较经营目标", category="query")
    semantics = ToolSemanticSpec(produces=(REPORT_TYPE,), publishes_artifact_references=True)

    def run(self, tool_input: CompareInput, context: ExtensionToolRunContext) -> ToolOutcome[CompareOutput]:
        pages, reads, artifacts = [], [], []
        for side, selection in (("actual", tool_input.actual), ("target", tool_input.target)):
            if context.is_cancelled():
                raise ToolInputError("经营对比已取消。")
            try:
                artifact = context.artifact(selection.artifact_id)
                if not artifact.resource_refs:
                    raise ValueError("Source needs durable resource provenance")
                read = context.read_artifact_representation(
                    artifact.id, DATAFRAME_REPRESENTATION_TYPE,
                    ArtifactRepresentationRequest(operation="page", parameters={
                        "page": 1, "page_size": MAX_SOURCE_ROWS, "count_mode": "exact",
                    }),
                )
                page = DataFramePage.model_validate(read.payload)
            except Exception:
                raise ToolInputError("经营来源不可读取，请选择同一会话中仍获授权的数据成果。") from None
            if page.has_next_page or page.source_truncated or page.page != 1:
                raise ToolInputError("来源超过完整比较范围或已截断，请先在数据库中聚合到不超过 500 个维度。")
            if page.row_count is not None and page.row_count != page.returned_row_count:
                raise ToolInputError("来源行数与读取范围不一致，不能将局部结果作为完整经营范围。")
            fingerprint = hashlib.sha256(json.dumps(page.model_dump(mode="json", exclude={"latency_ms"}),
                                                   sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
            pages.append(page)
            artifacts.append(artifact)
            reads.append(SourceRead(artifact_id=artifact.id, title=artifact.title, read_id=read.read_id,
                                    read_at=read.read_at, consistency=read.consistency,
                                    source_version=read.source_version, source_fingerprint=read.source_fingerprint,
                                    content_sha256=fingerprint, row_count=page.returned_row_count))
        report = compare(tool_input, pages[0], pages[1], (reads[0], reads[1]))
        refs = {ref.canonical(): ref for artifact in artifacts for ref in artifact.resource_refs}
        source_ids = dict.fromkeys(artifact.id for artifact in artifacts)
        summary = {"ready": "目标差异已计算", "partial": "目标差异已计算，部分维度缺少对应数据",
                   "blocked": "数据质量检查未通过，未生成金额结论"}[report.status]
        return ToolOutcome(output=CompareOutput(report=report), artifacts=(ArtifactDraft(
            key="comparison", type=REPORT_TYPE, schema_version=1,
            title=f"{tool_input.metric_label} · 目标对比",
            summary=summary, payload=report.model_dump(mode="json"), resource_refs=tuple(refs.values()),
            relations=tuple(ArtifactRelationDraft(relation=ArtifactRelationType.DERIVED_FROM, artifact_id=identity)
                            for identity in source_ids), select_if_none=True,
        ),))

    def project_observation(self, *, status, output, artifacts):
        report = output.get("report", {})
        facts = {key: report.get(key) for key in ("status", "method_version", "totals", "omitted_groups")}
        facts["quality_codes"] = [issue["code"] for issue in report.get("issues", [])]
        return ToolObservationProjection(summary="经营目标对比已结算。" if status == "success" else "经营目标对比未完成。",
                                         facts=facts, provider_payload=facts)


