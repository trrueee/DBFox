"""Model-facing tool contracts owned by the Data capability."""

from __future__ import annotations

from typing import Annotated, Literal

from dbfox_dlc_api import Field, ToolInputModel, ToolOutputModel
from pydantic import JsonValue, WithJsonSchema, model_validator

from .catalog_pack import Method
from .contracts import DataSourceCapability
from .inventory import InspectedColumnObject, InspectedTable

MAX_PREVIEW_ROWS = 20
MAX_SEARCH_QUERY_CHARS = 512

Identifier = Annotated[str, Field(min_length=1, max_length=256)]
ArtifactId = Annotated[str, Field(min_length=1, max_length=128)]
JsonObject = dict[str, JsonValue]


class DatabaseTargetInput(ToolInputModel):
    database_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=256,
        description=(
            "Authorized database resource ID. May be omitted only when the Run "
            "has exactly one authorized database."
        ),
    )


class CatalogOverviewOutput(ToolOutputModel):
    database_id: str
    database_name: str
    resource_version: str
    dialect: str
    capabilities: tuple[DataSourceCapability, ...]
    catalog_status: str
    last_sync_at: str | None = None
    table_count: int = Field(ge=0)
    mode: Literal["summary", "full"]
    catalog_revision: int = Field(ge=0)
    warnings: list[str] = Field(default_factory=list)
    schemas: list[JsonObject] = Field(default_factory=list)
    domains: list[JsonObject] = Field(default_factory=list)
    next_action_hint: str | None = None


class CatalogRefreshOutput(ToolOutputModel):
    database_id: str
    status: Literal["ready"]
    refreshed_at: str
    table_count: int = Field(ge=0)
    schema_count: int = Field(ge=0)
    catalog_revision: int = Field(ge=0)
    tables_created: int = Field(ge=0)
    tables_updated: int = Field(ge=0)
    tables_removed: int = Field(ge=0)
    columns_created: int = Field(ge=0)
    columns_updated: int = Field(ge=0)
    columns_removed: int = Field(ge=0)


class SchemaListCursor(ToolInputModel):
    schema_name: str = Field(max_length=256)
    table_name: Identifier
    table_id: ArtifactId


class SchemaListInput(DatabaseTargetInput):
    cursor: SchemaListCursor | None = Field(
        default=None,
        description="Exact cursor returned by the previous page; omit for the first page.",
    )
    limit: int = Field(default=20, ge=1, le=100)
    name_filter: str | None = Field(default=None, min_length=1, max_length=256)


class TableSummary(ToolOutputModel):
    table_id: str
    schema_name: str
    table_name: str
    qualified_name: str
    columns_count: int = Field(ge=0)
    row_count_estimate: int | None = Field(default=None, ge=0)
    table_type: str
    comment: str | None = None


class SchemaListOutput(ToolOutputModel):
    tables: list[TableSummary]
    next_cursor: SchemaListCursor | None = None
    returned_count: int = Field(ge=0)
    has_more: bool
    catalog_status: str
    catalog_revision: int = Field(ge=0)


class CatalogTableInput(DatabaseTargetInput):
    table: Identifier


class CatalogTableDetail(ToolOutputModel):
    database_id: str
    resource_version: str
    memory: list[JsonObject] = Field(default_factory=list)
    table: JsonObject
    columns: list[JsonObject]
    catalog_revision: int = Field(ge=0)


class SearchTerms(ToolInputModel):
    distinct_tables: bool = Field(
        default=False,
        description="Explore tables with English noun variants, snake_case components and one best hit per table per query. "
                    "For mixed languages, include likely translated identifiers as separate queries. "
                    "Leave off to locate multiple fields in one table.",
    )
    queries: list[
        Annotated[str, Field(min_length=1, max_length=MAX_SEARCH_QUERY_CHARS)]
    ] = Field(
        min_length=1,
        max_length=4,
        description=(
            "One to four concise semantic expressions. Include business terms and "
            "likely schema terms in the same call instead of repeating searches."
        ),
    )

    @model_validator(mode="after")
    def normalize_unique_queries(self) -> "SearchTerms":
        normalized = [query.strip() for query in self.queries]
        if any(not query for query in normalized):
            raise ValueError("Search queries must not be blank")
        if len({query.casefold() for query in normalized}) != len(normalized):
            raise ValueError("Search queries must be unique")
        object.__setattr__(self, "queries", normalized)
        return self


class SchemaSearchInput(DatabaseTargetInput, SearchTerms):
    limit_per_query: int = Field(default=8, ge=1, le=20)
    cursor: str | None = Field(default=None, pattern=r"^[1-9][0-9]{0,17}\.[0-9a-f]{64}$",
        description="Continue one query with its exact cursor, same database and distinct_tables setting.")

    @model_validator(mode="after")
    def single_continuation(self):
        if self.cursor and len(self.queries) != 1:
            raise ValueError("Continue one search expression at a time.")
        return self


class SchemaDiscoverInput(SearchTerms):
    database_ids: list[Identifier] = Field(min_length=2, max_length=8,
        description="Distinct authorized database or prepared dataset IDs. Compare only selected sources.")

    @model_validator(mode="after")
    def distinct_sources(self) -> "SchemaDiscoverInput":
        if len(self.database_ids) != len(set(self.database_ids)):
            raise ValueError("Choose distinct sources")
        return self


class SchemaDiscoverOutput(ToolOutputModel):
    queries: list[str]
    sources: list[JsonObject]
    cross_source_paths: list[JsonObject]
    unmatched_queries: list[str]


class SearchResultSet(ToolOutputModel):
    query: str
    engine: str
    tokens: list[str]
    results: list[JsonObject]
    returned_count: int = Field(ge=0)


class SchemaSearchOutput(ToolOutputModel):
    database_id: str
    resource_version: str
    table_context: list[JsonObject] = Field(default_factory=list)
    join_paths: list[JsonObject] = Field(default_factory=list)
    hints: list[str] = Field(default_factory=list)
    unmatched_queries: list[str] = Field(default_factory=list)
    searches: list[SearchResultSet]
    continuations: list[JsonObject] = Field(default_factory=list)
    candidates: list[JsonObject]
    returned_count: int = Field(ge=0)
    catalog_revision: int = Field(ge=0)


class InspectionCursor(ToolInputModel):
    fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    section: Literal["columns", "foreign_keys_out", "foreign_keys_in", "indexes", "primary_key"]
    offset: int = Field(ge=0)


class SchemaInspectInput(DatabaseTargetInput):
    note_id: int | None = Field(default=None, ge=1, le=2**63-1,
        description="Expand one current agent_note hit on the specified table. Not a confirmed definition.")
    notes_before: int | None = Field(default=None, ge=1, le=2**63-1,
        description="Continue the table's project notes using next_notes_before.")
    knowledge_term: str | None = Field(default=None, min_length=1, max_length=64,
        description="Exact confirmed_match.term to retrieve on a table, including older active definitions.")
    column_terms: list[Identifier] | None = Field(default=None, max_length=32, description=(
        "Optional literal fragments of column names, comments or types. Match any, keep keys and relationships. "
        "Use [] for structure without column details. Omit to read all columns."
    ))
    cursor: InspectionCursor | None = Field(
        default=None, description="Continue one table using its exact next_cursor. Use only that table in targets."
    )
    method: Method | None = Field(default=None, description=(
        "Optional method notes: commerce-analysis for metrics/funnels, commerce-modeling "
        "for grains, commerce-review for business review, commerce-diagnostics for operating changes, "
        "commerce-quality for data quality. Not query evidence."
    ))
    targets: list[Identifier] = Field(
        min_length=1,
        max_length=5,
        description='Tables or columns, for example ["orders", "orders.customer_id"].',
    )

    @model_validator(mode="after")
    def require_unique_targets(self) -> "SchemaInspectInput":
        if self.note_id and self.notes_before:
            raise ValueError("Use a note ID or a notes cursor.")
        if (self.cursor or self.note_id or self.notes_before) and len(self.targets) != 1:
            raise ValueError("Continue one inspection target at a time")
        normalized = [target.strip() for target in self.targets]
        if len({target.casefold() for target in normalized}) != len(normalized):
            raise ValueError("Inspection targets must be unique")
        object.__setattr__(self, "targets", normalized)
        return self


class SchemaInspection(ToolOutputModel):
    column_scope: JsonObject | None = Field(default=None, exclude_if=lambda value: value is None)
    section_counts: dict[str, int] | None = Field(default=None, exclude_if=lambda value: value is None)
    next_cursor: InspectionCursor | None = Field(default=None, exclude_if=lambda value: value is None)
    target: str
    details: Annotated[
        InspectedTable | InspectedColumnObject,
        Field(discriminator="object_type"),
    ]


class SchemaInspectOutput(ToolOutputModel):
    agent_notes: JsonObject | None = Field(default=None, exclude_if=lambda value: value is None)
    database_id: str
    resource_version: str
    omitted_context: list[str] = Field(default_factory=list)
    catalog_knowledge: JsonObject | None = Field(default=None, exclude_if=lambda value: value is None)
    method: JsonObject | None = Field(default=None, exclude_if=lambda value: value is None)
    inspections: list[SchemaInspection]
    published_guide: JsonObject | None = Field(default=None, exclude_if=lambda value: value is None)
    catalog_revision: int = Field(ge=0)


FilterScalar = Annotated[str, Field(max_length=4_000)] | int | float | bool | None


class PreviewFilterInput(ToolInputModel):
    column: Identifier
    op: Literal[
        "=", "!=", "<>", "<", ">", "<=", ">=", "LIKE", "NOT LIKE",
        "ILIKE", "NOT ILIKE", "IN", "NOT IN", "IS", "IS NOT",
    ] = "="
    value: FilterScalar | Annotated[list[FilterScalar], Field(max_length=100)] = None

    @model_validator(mode="after")
    def validate_operator_value_shape(self) -> "PreviewFilterInput":
        list_operator = self.op in {"IN", "NOT IN"}
        if list_operator and (not isinstance(self.value, list) or not self.value):
            raise ValueError(f"{self.op} requires a non-empty list value")
        if not list_operator and isinstance(self.value, list):
            raise ValueError(f"{self.op} requires a scalar value")
        return self


class PreviewOrderInput(ToolInputModel):
    column: Identifier
    direction: Literal["ASC", "DESC"] = "ASC"


class DataPreviewInput(DatabaseTargetInput):
    table: Identifier
    columns: list[Identifier] | None = Field(default=None, max_length=32)
    limit: int = Field(default=10, ge=1, le=MAX_PREVIEW_ROWS)
    where: PreviewFilterInput | None = None
    order_by: list[PreviewOrderInput] | None = Field(default=None, max_length=8)


class DataPreviewOutput(ToolOutputModel):
    table: str
    columns: list[str]
    returned_rows: int = Field(ge=0)
    limit_applied: int = Field(ge=1, le=MAX_PREVIEW_ROWS)
    rows: list[JsonObject]
    safe_sql: str
    parameters: JsonObject = Field(default_factory=dict, exclude=True)
    truncated: bool
    warnings: list[str] = Field(default_factory=list)
    column_summaries: list[JsonObject] = Field(default_factory=list)
    audit: JsonObject
    latency_ms: int = Field(ge=0)


class ProfileKey(ToolInputModel):
    table: Identifier = Field(description="Exact catalog table name, schema-qualified when ambiguous.")
    columns: list[Identifier] = Field(min_length=1, max_length=8, description="Ordered catalog column names.")


# Publish the actual object shape at the call site. Tool consumers that only
# inspect the property's type otherwise serialize a nullable $ref as text.
_Key = WithJsonSchema(ProfileKey.model_json_schema())


class KeyProfile(ToolInputModel):
    left: Annotated[ProfileKey, _Key]
    right: Annotated[ProfileKey | None, _Key] = Field(default_factory=lambda: None,
        description="Optional second key, paired by column position.")
    top_k: int | None = Field(
        default=None, ge=1, le=20,
        description="For left only, return frequent value tuples (k0, k1, ...), freq, total_rows and total_groups including NULL groups. Exposes values.",
    )

    @model_validator(mode="after")
    def check_keys(self) -> "KeyProfile":
        if self.right and self.top_k is not None:
            raise ValueError("Value distribution accepts one key only")
        if self.right and len(self.left.columns) != len(self.right.columns):
            raise ValueError("Profile keys must have the same number of columns")
        for key in (self.left, self.right):
            if key and len(set(key.columns)) != len(key.columns):
                raise ValueError("A profile key cannot repeat a column")
        return self


class SqlValidateInput(DatabaseTargetInput):
    for_dataset: bool = Field(default=False, strict=True, description=(
        "Preserve the SELECT's own scope for dataset_materialize on read-only dev/test sources. "
        "Live results still show a bounded sample. Over-budget captures fail without publishing partial data."))
    prepared: bool = Field(default=False, strict=True, description=(
        "Validate a dataset_compose program by database_id. Omit sql and profile. "
        "To revise the program, compose again with the original input IDs."))
    sql: str | None = Field(
        default=None,
        min_length=1,
        max_length=50_000,
        description="One read-only SELECT statement that answers the active user request.",
    )
    profile: Annotated[KeyProfile | None, WithJsonSchema(KeyProfile.model_json_schema())] = Field(
        default_factory=lambda: None,
        description="Instead of sql, measure key grain or join cardinality. Full aggregation may be expensive.",
    )

    @model_validator(mode="after")
    def one_request(self) -> "SqlValidateInput":
        if sum((self.sql is not None, self.profile is not None, self.prepared)) != 1:
            raise ValueError("Provide exactly one of sql, profile or prepared=true")
        return self


class SqlValidateOutput(ToolOutputModel):
    can_execute: bool
    requires_confirmation: bool
    safe_sql: str
    original_sql: str
    risk_level: str
    blocked_reasons: list[str]
    messages: list[str]
    execution_safety_decision: JsonObject


class SqlExecuteReadonlyInput(DatabaseTargetInput):
    validation_artifact_id: ArtifactId = Field(
        description="Exact SQL Artifact ID produced by sql_validate."
    )


class QueryResultOutput(ToolOutputModel):
    status: Literal["success"]
    success: Literal[True]
    row_count: int = Field(ge=0)
    columns: list[str]
    column_types: list[str]
    returned_rows: int = Field(ge=0)
    truncated: bool
    rows: list[JsonObject]
    safe_sql: str
    execution_time_ms: int | float = Field(ge=0)
    explain_plan: JsonValue | None = None
    warnings: list[str] = Field(default_factory=list)
    audit: JsonObject
    latency_ms: int = Field(ge=0)


class ResultInspectInput(ToolInputModel):
    result_artifact_id: ArtifactId
    page: int = Field(default=1, ge=1, le=1_000_000)
    page_size: int = Field(
        default=20,
        ge=1,
        le=20,
        description=(
            "Bounded model observation page. Use a smaller page_size when the "
            "returned window reports response-byte truncation."
        ),
    )


class ResultInspectOutput(ToolOutputModel):
    result_artifact_id: str
    referenced_artifact_ids: list[str]
    query_fingerprint: str
    columns: list[str]
    rows: list[JsonObject]
    page: int = Field(ge=1)
    page_size: int = Field(ge=1)
    row_count: int | None = Field(default=None, ge=0)
    returned_rows: int = Field(ge=0)
    has_next_page: bool
    latency_ms: int | float = Field(ge=0)
    warnings: list[str] = Field(default_factory=list)
    notices: list[str] = Field(default_factory=list)


class ResultProfileInput(ToolInputModel):
    result_artifact_id: ArtifactId
    columns: list[Identifier] = Field(
        default_factory=list,
        max_length=12,
        description=(
            "Optional result columns to profile. Leave empty to profile the first "
            "twelve columns in the verified result."
        ),
    )
    sample_size: int = Field(default=500, ge=20, le=500)
    top_k: int = Field(default=8, ge=1, le=20)

    @model_validator(mode="after")
    def validate_unique_columns(self) -> "ResultProfileInput":
        if len(set(self.columns)) != len(self.columns):
            raise ValueError("columns must not contain duplicates")
        return self


class ResultProfileOutput(ToolOutputModel):
    result_artifact_id: str
    referenced_artifact_ids: list[str]
    query_fingerprint: str
    profiled_columns: list[str]
    profiles: list[JsonObject]
    sample_size: int = Field(ge=0)
    sample_truncated: bool
    warnings: list[str] = Field(default_factory=list)
