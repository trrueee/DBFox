from __future__ import annotations

from hashlib import sha256
from typing import Annotated, Literal
from pathlib import Path

from dbfox_dlc_api import BaseModel, ConfigDict, Field, ResourceScopeRef, json_dumps
from pydantic import JsonValue

DatabaseProvider = Literal["mysql", "postgresql", "sqlite"]
Environment = Literal["dev", "test", "staging", "prod"]
DataSourceCapability = Literal[
    "sql_queryable",
    "schema_discoverable",
    "tabular_readable",
    "range_readable",
    "materializable",
    "exportable",
    "writable",
]
QUERY_SOURCE_CAPABILITIES: tuple[DataSourceCapability, ...] = (
    "sql_queryable", "schema_discoverable", "tabular_readable", "exportable",
)
WORKBOOK_SOURCE_CAPABILITIES: tuple[DataSourceCapability, ...] = (
    "range_readable", "materializable",
)


class ConnectionProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    project_id: str
    name: str
    provider: DatabaseProvider
    host: str | None = None
    port: int | None = None
    username: str | None = None
    password_credential_ref: str | None = None
    connection_mode: Literal["direct"] = "direct"
    is_read_only: bool = False
    environment: Environment = "dev"
    ssh_enabled: bool = False
    ssh_host: str | None = None
    ssh_port: int | None = None
    ssh_username: str | None = None
    ssh_password_credential_ref: str | None = None
    ssh_pkey_path: str | None = None
    ssh_key_passphrase_credential_ref: str | None = None
    ssl_enabled: bool = False
    ssl_ca_path: str | None = None
    ssl_cert_path: str | None = None
    ssl_key_path: str | None = None
    ssl_verify_identity: bool = True
    connection_generation: int = Field(ge=1)
    status: str = "active"
    created_at: str
    updated_at: str


class DatabaseResource(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    connection_profile_id: str
    database_name: str
    display_name: str
    resource_generation: int = Field(ge=1)
    catalog_revision: int = Field(ge=0)
    catalog_refreshed_at: str | None = None
    status: str = "active"
    created_at: str
    updated_at: str


class DatabaseHandle(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    profile: ConnectionProfile
    database: DatabaseResource
    scope_version: str

    @property
    def id(self) -> str:
        return self.database.id

    @property
    def dialect(self) -> str:
        return self.profile.provider

    @property
    def project_id(self) -> str:
        return self.profile.project_id

    @property
    def environment(self) -> str:
        return self.profile.environment

    @property
    def is_read_only(self) -> bool:
        return self.profile.is_read_only

    @property
    def display_name(self) -> str:
        return self.database.display_name


class WorkbookColumn(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    name: str
    type: str
    source_column: int | None


class WorkbookRegion(BaseModel):
    """Explicit detail rows; constant context comes from original sheet cells."""
    model_config = ConfigDict(extra="forbid", frozen=True)
    data_range: str = Field(min_length=2, max_length=32, description="Detail cells only, e.g. A4:E13; uses the shared header_row and selected column positions.")
    context_cells: dict[Annotated[str, Field(min_length=1, max_length=64)], Annotated[str, Field(min_length=2, max_length=16)]] = Field(default_factory=dict, max_length=4)


class WorkbookSource(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    attachment_id: str
    content_sha256: str
    sheet: str
    header_row: int
    excluded_rows: dict[int, str] = Field(default_factory=dict)
    null_counts: dict[str, int] = Field(default_factory=dict)
    currency_values: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    regions: tuple[WorkbookRegion, ...] = ()
    unselected_nonempty_rows: int = 0


TabularFileFormat = Literal["csv", "json", "parquet"]
TABULAR_FILE_ARTIFACT_TYPE = "dbfox.data.tabular_file"


class TabularFileSource(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    attachment_id: str
    content_sha256: str
    format: TabularFileFormat


class ResultDatasetSource(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    unwindowed: bool = Field(default=False, exclude_if=lambda value: not value)
    result_artifact_id: str
    sql_artifact_id: str
    query_fingerprint: str
    resource: ResourceScopeRef
    retention: Literal["session"] = "session"


class ReconciledDatasetSource(BaseModel):
    """One versioned Python reduction of a specific SQL snapshot; never a file import."""
    model_config = ConfigDict(extra="forbid", frozen=True)

    resource: ResourceScopeRef
    input_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    input_rows: int = Field(ge=0)
    result_artifact_id: str
    sql_artifact_id: str
    query_fingerprint: str
    recipe: Literal["deduplicate_sum.v1"]
    record_column: str
    group_column: str
    value_column: str
    python_version: str
    duckdb_version: str

    def output_version(self, project_id: str, session_id: str) -> str:
        payload = json_dumps([project_id, session_id, self.model_dump(mode="json")], canonical=True)
        return sha256(payload.encode()).hexdigest()


class ComputeInputBinding(BaseModel):
    """An exact parent object, not a path, live credential, or row preview."""
    model_config = ConfigDict(extra="forbid", frozen=True)

    alias: str = Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")
    resource: ResourceScopeRef
    input_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    input_rows: int = Field(ge=0)


class ComputeBundleSource(BaseModel):
    """Keep the private SQL text out of model-facing provenance."""
    model_config = ConfigDict(extra="forbid", frozen=True)

    inputs: tuple[ComputeInputBinding, ...] = Field(min_length=1, max_length=4)
    language: Literal["sql"]
    policy: Literal["bounded-duckdb.v1", "bounded-duckdb.v2"]
    program_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    executed_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    duckdb_version: str
    sqlglot_version: str

    def output_version(self, project_id: str, session_id: str) -> str:
        payload = json_dumps([project_id, session_id, self.model_dump(mode="json")], canonical=True)
        return sha256(payload.encode()).hexdigest()


class ComputeResultSource(ResultDatasetSource):
    """A normal SQL snapshot with all input bindings, not a separate result store."""
    computation: ComputeBundleSource

    def job_id(self) -> str:
        return "job_" + sha256(self.result_artifact_id.encode()).hexdigest()


class PythonExchangeSource(BaseModel):
    """Submitted output hashes do not attest to Python execution."""
    model_config = ConfigDict(extra="forbid", frozen=True)

    exchange_id: str = Field(pattern=r"^py_[0-9a-f]{32}$")
    inputs: tuple[ComputeInputBinding, ...] = Field(min_length=1, max_length=4)
    language: Literal["python"] = "python"
    verification: Literal["operator_submitted_unverified"] = "operator_submitted_unverified"
    packet_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    program_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    table_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    def output_version(self, project_id: str, session_id: str) -> str:
        payload = json_dumps([project_id, session_id, self.model_dump(mode="json")], canonical=True)
        return sha256(payload.encode()).hexdigest()


class FlowPythonSource(BaseModel):
    """Local execution receipt. The operator remains responsible for program semantics."""
    model_config = ConfigDict(extra="forbid", frozen=True)
    inputs: tuple[ComputeInputBinding, ...] = Field(min_length=1, max_length=4)
    verification: Literal["local_python"] = "local_python"
    program_sha256: str
    parameters_sha256: str
    parquet_sha256: str
    environment: str

    def output_version(self, project_id: str, session_id: str) -> str:
        payload = json_dumps([project_id, session_id, self.model_dump(mode="json")], canonical=True)
        return sha256(payload.encode()).hexdigest()


class ParquetExchangeSource(BaseModel):
    """Explicitly imported bytes. Parentage is declared, not proof of program execution."""
    model_config = ConfigDict(extra="forbid", frozen=True)
    inputs: tuple[ComputeInputBinding, ...] = Field(min_length=1, max_length=4)
    workspace: ResourceScopeRef
    filename: str
    parquet_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    verification: Literal["external_program_unverified"] = "external_program_unverified"

    def output_version(self, project_id: str, session_id: str) -> str:
        payload = json_dumps([project_id, session_id, self.model_dump(mode="json")], canonical=True)
        return sha256(payload.encode()).hexdigest()


ManagedDatasetSource = FlowPythonSource | ParquetExchangeSource | ComputeResultSource | ResultDatasetSource | ReconciledDatasetSource | ComputeBundleSource | PythonExchangeSource
FileDatasetSource = WorkbookSource | TabularFileSource | ManagedDatasetSource


class FileDatasetHandle(BaseModel):
    """A managed, conversation-owned DuckDB query source."""
    model_config = ConfigDict(extra="forbid", frozen=True)
    id: str
    scope_version: str
    project_id: str
    session_id: str
    display_name: str
    path: Path
    source_path: Path | None = None
    file_sha256: str
    byte_count: int | None = None
    source: FileDatasetSource
    compute_program: str | None = Field(default=None, max_length=8192)
    columns: tuple[WorkbookColumn, ...]
    row_count: int
    created_at: str
    dialect: Literal["duckdb"] = "duckdb"
    environment: Literal["dev"] = "dev"
    is_read_only: Literal[True] = True

    def catalog_table(self) -> dict[str, JsonValue]:
        return {"id": self.id + ":data", "database_resource_id": self.id,
                "schema_name": "main", "table_name": "data", "object_type": "table",
                "comment": self.display_name, "row_count_estimate": self.row_count,
                "columns_count": len(self.columns) + int(not isinstance(self.source, ManagedDatasetSource))}

    def catalog_columns(self) -> list[dict[str, JsonValue]]:
        columns: list[dict[str, JsonValue]] = [{"column_name": column.name, "data_type": column.type, "ordinal_position": index + 1,
                 "is_nullable": True, "is_primary_key": False,
                 "comment": (
                     "去重汇总字段" if isinstance(self.source, ReconciledDatasetSource)
                     else "多源计算字段" if isinstance(self.source, (ComputeBundleSource, ComputeResultSource, PythonExchangeSource, FlowPythonSource, ParquetExchangeSource))
                     else "已物化查询字段" if isinstance(self.source, ResultDatasetSource)
                     else f"来源字段 {column.source_column}" if column.source_column else "原表区块上下文，单元格来源见工作簿配方"
                 )}
                for index, column in enumerate(self.columns)]
        if isinstance(self.source, ManagedDatasetSource):
            return columns
        return columns + [{
                    "column_name": "__source_row", "data_type": "BIGINT", "ordinal_position": len(self.columns) + 1,
                    "is_nullable": False, "is_primary_key": False,
                    "comment": "原始Excel行号" if isinstance(self.source, WorkbookSource) else "源文件数据记录序号",
                }]


QuerySourceHandle = DatabaseHandle | FileDatasetHandle


class EmptyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProfileIdInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile_id: str = Field(min_length=1, max_length=128)


class DatabaseIdInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    database_id: str = Field(min_length=1, max_length=128)


class ConsoleExecuteInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    database_id: str = Field(min_length=1, max_length=128)
    sql: str = Field(min_length=1, max_length=50_000)
    question: str | None = Field(default=None, max_length=20_000)
    session_id: str | None = Field(default=None, min_length=1, max_length=128)
    execution_id: str | None = Field(default=None, min_length=1, max_length=128)


class ConsoleExecuteOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["success", "blocked"]
    run_id: str
    session_id: str
    sql_artifact_id: str
    safety_artifact_id: str
    result_artifact_id: str | None = None
    columns: list[str] = Field(default_factory=list)
    rows: list[dict[str, JsonValue]] = Field(default_factory=list)
    row_count: int = Field(default=0, ge=0)
    returned_rows: int = Field(default=0, ge=0)
    truncated: bool = False
    warnings: list[str] = Field(default_factory=list)
    messages: list[str] = Field(default_factory=list)


class TablePreviewOperationOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str
    session_id: str
    result_artifact_id: str
    table: str
    columns: list[str]
    rows: list[dict[str, JsonValue]] = Field(default_factory=list)
    returned_rows: int = Field(ge=0)
    truncated: bool
    warnings: list[str] = Field(default_factory=list)


class CreateProfileInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    provider: DatabaseProvider
    host: str | None = Field(default=None, max_length=255)
    port: int | None = Field(default=None, ge=1, le=65_535)
    username: str | None = Field(default=None, max_length=255)
    password_credential_ref: str | None = Field(default=None, min_length=1, max_length=256)
    is_read_only: bool = False
    environment: Environment = "dev"
    ssh_enabled: bool = False
    ssh_host: str | None = Field(default=None, max_length=255)
    ssh_port: int | None = Field(default=None, ge=1, le=65_535)
    ssh_username: str | None = Field(default=None, max_length=255)
    ssh_password_credential_ref: str | None = Field(default=None, min_length=1, max_length=256)
    ssh_pkey_path: str | None = Field(default=None, max_length=1024)
    ssh_key_passphrase_credential_ref: str | None = Field(default=None, min_length=1, max_length=256)
    ssl_enabled: bool = False
    ssl_ca_path: str | None = Field(default=None, max_length=1024)
    ssl_cert_path: str | None = Field(default=None, max_length=1024)
    ssl_key_path: str | None = Field(default=None, max_length=1024)
    ssl_verify_identity: bool = True
    initial_database_name: str | None = Field(default=None, min_length=1, max_length=1024)
    initial_database_display_name: str | None = Field(default=None, min_length=1, max_length=128)


class UpdateProfileInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile_id: str = Field(min_length=1, max_length=128)
    expected_generation: int = Field(ge=1)
    name: str = Field(min_length=1, max_length=128)
    host: str | None = Field(default=None, max_length=255)
    port: int | None = Field(default=None, ge=1, le=65_535)
    username: str | None = Field(default=None, max_length=255)
    password_credential_ref: str | None = Field(default=None, min_length=1, max_length=256)
    is_read_only: bool = False
    environment: Environment = "dev"
    ssh_enabled: bool = False
    ssh_host: str | None = Field(default=None, max_length=255)
    ssh_port: int | None = Field(default=None, ge=1, le=65_535)
    ssh_username: str | None = Field(default=None, max_length=255)
    ssh_password_credential_ref: str | None = Field(default=None, min_length=1, max_length=256)
    ssh_pkey_path: str | None = Field(default=None, max_length=1024)
    ssh_key_passphrase_credential_ref: str | None = Field(default=None, min_length=1, max_length=256)
    ssl_enabled: bool = False
    ssl_ca_path: str | None = Field(default=None, max_length=1024)
    ssl_cert_path: str | None = Field(default=None, max_length=1024)
    ssl_key_path: str | None = Field(default=None, max_length=1024)
    ssl_verify_identity: bool = True


class AddDatabaseInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile_id: str = Field(min_length=1, max_length=128)
    database_name: str = Field(min_length=1, max_length=1024)
    display_name: str | None = Field(default=None, min_length=1, max_length=128)


class UpdateDatabaseInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    database_id: str = Field(min_length=1, max_length=128)
    expected_generation: int = Field(ge=1)
    database_name: str = Field(min_length=1, max_length=1024)
    display_name: str = Field(min_length=1, max_length=128)


class ProfileWithDatabases(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    profile: ConnectionProfile
    databases: tuple[DatabaseResource, ...] = ()


class ProfileListOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    profiles: tuple[ProfileWithDatabases, ...] = ()


class DeleteOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    deleted: bool


class BackupCreateInput(DatabaseIdInput):
    label: str | None = Field(default=None, max_length=128)


class BackupListInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    database_id: str | None = Field(default=None, min_length=1, max_length=128)


class BackupRestoreInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    backup_id: str = Field(min_length=1, max_length=128)
    expected_resource_version: str = Field(min_length=1, max_length=128)
    confirmation: Literal["restore-to-isolated-database"]


class BackupRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    project_id: str
    database_resource_id: str
    resource_version: str
    label: str | None = None
    backup_type: str
    status: str
    file_size_bytes: int | None = Field(default=None, ge=0)
    checksum_sha256: str | None = None
    source_database_name: str
    started_at: str
    completed_at: str | None = None


class BackupListOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    backups: tuple[BackupRecord, ...] = ()


class RestoreResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    backup_id: str
    database_resource_id: str
    status: Literal["success"]
    source_database_name: str
    target_database_name: str
    previous_resource_version: str
    committed_resource_version: str
    validated_table_count: int = Field(ge=0)
    completed_at: str
