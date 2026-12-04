"""Bounded business comparison contracts, independent of source storage."""
from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from dbfox_dlc_api import ToolInputModel, ToolOutputModel

REPORT_TYPE = "dbfox.ecommerce.target_comparison"
METHOD_VERSION: Literal["sales-target-comparison@1"] = "sales-target-comparison@1"
MAX_SOURCE_ROWS = 500
MAX_DETAIL_ROWS = 50
ArtifactId = Annotated[str, Field(pattern=r"^artifact_[A-Za-z0-9_-]+$", max_length=128)]
Column = Annotated[str, Field(min_length=1, max_length=256, description="Canonical DataFrameField.key, not its display name")]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SourceMapping(Contract):
    amount_unit: Literal["major", "minor"] = Field(
        default="major", description="major uses declared currency units; minor divides by exactly 100, with no ISO minor-unit inference"
    )
    dimension: Column
    amount: Column
    scope_basis: Literal["columns", "declared"] = Field(
        default="columns", description="columns verifies each row; declared applies the requested period/currency as an explicit unverified scope declaration"
    )
    currency: Column | None = None
    period_start: Column | None = None
    period_end_exclusive: Column | None = None

    @model_validator(mode="after")
    def distinct_columns(self) -> SourceMapping:
        scope_columns = [self.currency, self.period_start, self.period_end_exclusive]
        if self.scope_basis == "columns" and not all(scope_columns):
            raise ValueError("Row-verified scope requires currency and both period columns")
        if self.scope_basis == "declared" and any(scope_columns):
            raise ValueError("Declared scope cannot silently ignore selected scope columns")
        columns = [column for column in (self.dimension, self.amount, *scope_columns) if column is not None]
        if len(set(columns)) != len(columns):
            raise ValueError("Each business field must select a distinct source column")
        return self


class SourceSelection(SourceMapping):
    artifact_id: ArtifactId


class CompareInput(ToolInputModel):
    actual: SourceSelection
    target: SourceSelection
    period_start: date
    period_end_exclusive: date
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    metric_label: str = Field(default="销售金额", min_length=1, max_length=80)

    @model_validator(mode="after")
    def ordered_period(self) -> CompareInput:
        if self.period_end_exclusive <= self.period_start:
            raise ValueError("The comparison period must have an exclusive end after its start")
        return self


class SourceRead(Contract):
    artifact_id: ArtifactId
    title: str
    read_id: str
    read_at: str
    consistency: Literal["durable_snapshot", "live_reexecution"]
    source_version: str
    source_fingerprint: str
    content_sha256: str
    row_count: int = Field(ge=0, le=MAX_SOURCE_ROWS)


class QualityIssue(Contract):
    code: str
    severity: Literal["error", "warning"]
    message: str
    source: Literal["actual", "target", "comparison"]
    row: int | None = None
    field: str | None = None


class DimensionFinding(Contract):
    """One bounded derived business finding, never a source result-row container."""
    dimension: str
    actual: str | None
    target: str | None
    gap: str | None
    shortfall: str | None
    attainment_percent: str | None
    status: Literal["comparable", "missing_actual", "missing_target"]


class ComparisonTotals(Contract):
    observed_actual: str
    observed_target: str
    comparable_actual: str
    comparable_target: str
    comparable_gap: str
    attainment_percent: str | None
    comparable_groups: int
    total_groups: int


class ComparisonReport(Contract):
    method_version: Literal["sales-target-comparison@1"] = METHOD_VERSION
    status: Literal["ready", "partial", "blocked"]
    request: CompareInput
    sources: tuple[SourceRead, SourceRead]
    issues: list[QualityIssue] = Field(max_length=24)
    totals: ComparisonTotals | None = None
    findings: list[DimensionFinding] = Field(default_factory=list, max_length=MAX_DETAIL_ROWS)
    omitted_groups: int = Field(default=0, ge=0)
    limitations: tuple[str, ...] = (
        "指标口径与业务范围由所选查询及用户声明决定；本次不认证 GMV 或净收入定义。",
        "两个来源独立读取，不构成跨来源事务快照；本成果保留本次计算结果与读取凭据。",
        "缺少对应维度的数据不会自动按零处理；差异分解不证明经营变化的因果关系。",
    )


class CompareOutput(ToolOutputModel):
    report: ComparisonReport


