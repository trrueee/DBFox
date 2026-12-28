"""Durable Artifact payload contracts owned by the Data capability."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue
from .contracts import FileDatasetSource
from .tool_contracts import KeyProfile

SQL_ARTIFACT_TYPE = "dbfox.data.sql"
SAFETY_ARTIFACT_TYPE = "dbfox.data.safety"
RESULT_VIEW_ARTIFACT_TYPE = "dbfox.data.result_view"
SNAPSHOT_ARTIFACT_TYPE = "dbfox.data.snapshot"


class CatalogProfile(KeyProfile):
    """Catalog binding of a generated aggregate, never an execution input."""

    catalog_revision: int = Field(alias="catalogRevision", ge=1, strict=True)


class SqlArtifactPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    unwindowed: bool = Field(default=False, exclude_if=lambda value: not value)
    sql: str
    safe_sql: str = Field(alias="safeSql")
    dialect: str
    query_fingerprint: str = Field(alias="queryFingerprint")
    parameters: dict[str, JsonValue] = Field(default_factory=dict)
    source: FileDatasetSource | None = None
    key_profile: CatalogProfile | None = Field(
        alias="keyProfile", default=None, exclude_if=lambda value: value is None,
    )


class SafetyArtifactPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    can_execute: bool = Field(alias="canExecute")
    requires_approval: bool = Field(alias="requiresApproval")
    risk_level: str = Field(alias="riskLevel")
    blocked_reasons: list[str] = Field(alias="blockedReasons")
    messages: list[str]
    datasource_id: str = Field(alias="datasourceId")
    policy: str
    original_sql: str = Field(alias="originalSql")
    safe_sql: str = Field(alias="safeSql")
    passed: bool
    guardrail: dict[str, JsonValue]
    schema_warnings: list[str] = Field(alias="schemaWarnings")
    scope_state: dict[str, JsonValue] = Field(alias="scopeState")


class SnapshotBackedResultViewArtifactPayload(BaseModel):
    """Historical Result schema whose rows live in the Data durable store."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    source_sql_artifact_id: str = Field(alias="sourceSqlArtifactId", min_length=1)
    query_fingerprint: str = Field(alias="queryFingerprint")
    datasource_generation: str | int | None = Field(alias="datasourceGeneration")
    columns: list[Any] = Field(default_factory=list)
    row_count: int = Field(alias="rowCount", ge=0)
    returned_rows: int = Field(alias="returnedRows", ge=0)
    latency_ms: int | float | None = Field(alias="latencyMs", default=None, ge=0)
    executed_at: str = Field(alias="executedAt", min_length=1)
    truncated: bool = False
    evidence_kind: Literal["sample_rows", "query_result"] = Field(
        alias="evidenceKind",
        default="query_result",
    )


class ResultViewArtifactPayload(BaseModel):
    """Reference-only Result schema; current values are read through its SQL source."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    backend: Literal["sql_reexecution"]
    source: FileDatasetSource | None = None
    source_sql_artifact_id: str = Field(alias="sourceSqlArtifactId", min_length=1)
    query_fingerprint: str = Field(alias="queryFingerprint", min_length=1)
    datasource_generation: str | int = Field(alias="datasourceGeneration")
    columns: list[str] = Field(default_factory=list, max_length=256)
    row_count: int = Field(alias="rowCount", ge=0)
    returned_rows: int = Field(alias="returnedRows", ge=0)
    latency_ms: int | float | None = Field(alias="latencyMs", default=None, ge=0)
    executed_at: str = Field(alias="executedAt", min_length=1)
    truncated: bool = False
    evidence_kind: Literal["query_result"] = Field(
        alias="evidenceKind",
        default="query_result",
    )


class _SnapshotMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    source_sql_artifact_id: str = Field(alias="sourceSqlArtifactId", min_length=1)
    query_fingerprint: str = Field(alias="queryFingerprint", min_length=1)
    datasource_generation: str | int = Field(alias="datasourceGeneration")
    columns: list[str] = Field(default_factory=list, max_length=256)
    row_count: int = Field(alias="rowCount", ge=0)
    captured_at: str = Field(alias="capturedAt", min_length=1)
    truncated: bool = False
    redacted: bool = False


class SnapshotArtifactPayload(_SnapshotMetadata):
    """Historical immutable snapshot stored by the Data capability."""

    backend: Literal["durable_snapshot"]
    evidence_kind: Literal["sample_rows", "query_snapshot"] = Field(
        alias="evidenceKind",
    )


class DatasetSnapshotArtifactPayload(_SnapshotMetadata):
    backend: Literal["duckdb_dataset"]
    evidence_kind: Literal["query_snapshot"] = Field(alias="evidenceKind")
    dataset_id: str = Field(alias="datasetId", pattern=r"^dataset_[0-9a-f]{32}$")
    source_result_artifact_id: str = Field(alias="sourceResultArtifactId", min_length=1)
    byte_count: int = Field(alias="byteCount", gt=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    retention: Literal["session"]
