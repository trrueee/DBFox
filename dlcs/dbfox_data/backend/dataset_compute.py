"""Session data programs. User SQL only runs through Data's existing Artifact chain."""
from __future__ import annotations

from hashlib import sha256
from typing import Literal

import duckdb
import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import build_scope, Scope

from dbfox_dlc_api import (
    BaseTool, ExtensionToolRunContext, ToolExecutionSpec, ToolInputModel, ToolObservationProjection,
    ToolOutputModel, ToolPolicy, ToolPresentation, ToolResourceRequirement, ToolSemanticSpec,
    BaseModel, ConfigDict, DlcOperationError, DlcOperationSpec, Field,
    RequestedResourceRef, ResourceScopeRef, ToolInputError,
)

from .artifact_contracts import SQL_ARTIFACT_TYPE, RESULT_VIEW_ARTIFACT_TYPE, SNAPSHOT_ARTIFACT_TYPE
from .contracts import (
    ComputeBundleSource, ComputeInputBinding, ComputeResultSource, DatabaseHandle, FileDatasetHandle,
    ManagedDatasetSource, ParquetExchangeSource, FlowPythonSource, PythonExchangeSource, ResultDatasetSource, WorkbookColumn,
)
from .dataset_limits import MAX_DATASET_BYTES, MAX_DATASET_COLUMNS
from .dataset_materialization import capture_schema, measure_payload, publish_dataset, snapshot_writer
from .database_selection import select_database
from .key_profile import dataset_profile_sql
from .tool_contracts import Identifier, KeyProfile, ProfileKey
from .resource_kind import DATABASE_RESOURCE_KIND as DATABASE
from .sql.guardrail import guardrail_check_with_ast
from .sql.readonly_query import parse_single_readonly_query
from .workbook_query import validate_workbook_query


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CaptureRequest(_Request):
    database_id: str = Field(min_length=1, max_length=128)
    resource_version: str = Field(pattern=r"^[0-9]+:[0-9]+$")
    sql: str = Field(min_length=1, max_length=8192)


class DatasetRef(_Request):
    database_id: str = Field(pattern=r"^(tab|wb|dataset)_[0-9a-f]{32}$")
    resource_version: str = Field(pattern=r"^[0-9a-f]{64}$")


class NamedInput(DatasetRef):
    alias: str = Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")


class ComputeRequest(_Request):
    inputs: tuple[NamedInput, ...] = Field(min_length=1, max_length=4)
    language: Literal["sql", "python"]
    program: str = Field(min_length=1, max_length=8192)


class DatasetListRequest(_Request):
    offset: int = Field(default=0, ge=0)
    search: str = Field(default="", max_length=120)


class DatasetSummary(DatasetRef):
    name: str
    row_count: int
    column_count: int
    columns: tuple[WorkbookColumn, ...]
    created_at: str
    has_program: bool


class DatasetDescription(DatasetSummary):
    input_versions: tuple[ComputeInputBinding, ...] = ()
    python_execution: Literal["operator_submitted_unverified", "external_program_unverified", "local_python"] | None = None
    sha256: str


class CaptureSource(_Request):
    dialect: Literal["sqlite", "mysql", "postgresql"]
    database_id: str
    resource_version: str
    name: str


class DatasetList(_Request):
    datasets: tuple[DatasetSummary, ...]
    capture_sources: tuple[CaptureSource, ...]
    next_offset: int | None = None


class SnapshotReceipt(DatasetRef):
    session_id: str
    project_id: str
    run_id: str
    sql_artifact_id: str
    result_artifact_id: str
    snapshot_artifact_id: str
    columns: tuple[WorkbookColumn, ...]
    row_count: int
    sha256: str
    captured_at: str
    scope: Literal["captured_query_window"] = "captured_query_window"
    messages: tuple[str, ...]


class ComputeReceipt(SnapshotReceipt):
    job_id: str
    source: ComputeResultSource


class SavedProgram(_Request):
    job_id: str
    source: ComputeResultSource
    program: str


def _deny(code="COMPUTE_UNAVAILABLE"):
    raise DlcOperationError(code=code, status_code=409,
                            message="请检查当前会话、数据集版本、记录范围以及只读查询。")


def _authorized(store, context, ref: DatasetRef) -> FileDatasetHandle:
    wanted = ResourceScopeRef(kind=DATABASE, id=ref.database_id, version=ref.resource_version)
    if wanted not in {item.to_scope_ref() for item in store.session_file_datasets(context)}:
        _deny("COMPUTE_INPUT_UNAVAILABLE")
    handle = store.resolve(wanted)
    if (not isinstance(handle, FileDatasetHandle) or handle.session_id != context.session_id
            or handle.project_id != context.project_id or isinstance(handle.source, ComputeBundleSource)):
        _deny("COMPUTE_INPUT_UNAVAILABLE")
    return handle


def _artifact(outcome, kind, ref):
    artifacts = [a for a in outcome.artifacts if a.type == kind and a.resource_refs == (ref,)]
    if outcome.status != "success" or len(artifacts) != 1:
        _deny("COMPUTE_ARTIFACT_UNAVAILABLE")
    return artifacts[0]


def _snapshot(store, context, handle, sql):
    """Same three registered tools for source acquisition and compiled programs."""
    ref = ResourceScopeRef(kind=DATABASE, id=handle.id, version=handle.scope_version)
    with context.require_action_runs().start(
        title="数据集计算", question="按已校验的查询范围保存完整结果",
        requested_resources=(RequestedResourceRef(kind=DATABASE, id=handle.id),),
        session_id=context.session_id,
    ) as action:
        check = action.invoke("sql_validate", {"database_id": handle.id, "sql": sql, "for_dataset": True})
        if (check.status != "success" or not check.output.get("can_execute")
                or check.output.get("requires_confirmation")):
            reasons = {"select_star": "请用明确列名替换 SELECT *。",
                       "schema_error": "EXPLAIN 未识别表或字段，请核对来源与上游列名。",
                       "function_unavailable": "来源不支持该函数或参数组合，可在下游 SQL 或 Python 节点计算。",
                       "projection_mismatch": "集合运算两侧的结果列数不同，请核对每段 SELECT 的投影列。",
                       "syntax_error": "EXPLAIN 发现语法错误，请核对节点 SQL 方言。",
                       "guardrail_reject": "请使用单条只读 SELECT，明确投影列并检查表达式。"}
            hints = [reasons[r] for r in check.output.get("blocked_reasons", []) if r in reasons]
            if isinstance(handle, FileDatasetHandle) and hints:
                hints.extend(check.output.get("messages", []))
            if check.output.get("requires_confirmation") and not hints:
                hints.append("此查询需要人工审批，流程不会代为确认。")
            raise DlcOperationError(code="COMPUTE_SQL_REJECTED", status_code=409,
                                    message=" ".join(hints) or "请核对已授权的表、字段和只读 SQL。")
        validation = _artifact(check, SQL_ARTIFACT_TYPE, ref)
        safe = validation.payload["safeSql"]
        bundle = isinstance(handle, FileDatasetHandle)
        if bundle and sha256(safe.encode()).hexdigest() != handle.source.executed_sha256:
            _deny("COMPUTE_PROGRAM_CHANGED")
        query = action.invoke("sql_execute_readonly", {
            "database_id": handle.id, "validation_artifact_id": validation.id,
        })
        result = _artifact(query, RESULT_VIEW_ARTIFACT_TYPE, ref)
        captured = action.invoke("dataset_materialize", {"result_artifact_id": result.id})
        snapshot = _artifact(captured, SNAPSHOT_ARTIFACT_TYPE, ref)
        dataset = store.resolve_artifact_database(captured.output["database_id"], captured.output["resource_version"])
        if (not isinstance(dataset, FileDatasetHandle) or dataset.session_id != context.session_id
                or dataset.project_id != context.project_id or not isinstance(dataset.source, ResultDatasetSource)
                or dataset.source.resource != ref or dataset.source.result_artifact_id != result.id
                or dataset.source.sql_artifact_id != validation.id or dataset.file_sha256 != snapshot.payload["sha256"]):
            _deny()
        if bundle and not isinstance(dataset.source, ComputeResultSource):
            _deny("COMPUTE_PROGRAM_CHANGED")
        messages = list(check.output["messages"])
        if not dataset.source.unwindowed:
            _deny("COMPUTE_PROGRAM_CHANGED")
        values = dict(
            session_id=dataset.session_id, project_id=dataset.project_id, run_id=action.run_id,
            sql_artifact_id=validation.id, result_artifact_id=result.id, snapshot_artifact_id=snapshot.id,
            database_id=dataset.id, resource_version=dataset.scope_version, columns=dataset.columns,
            sha256=dataset.file_sha256, row_count=dataset.row_count, captured_at=dataset.created_at,
            messages=tuple(messages),
        )
        receipt = (ComputeReceipt(**values, job_id=dataset.source.job_id(), source=dataset.source)
                   if bundle else SnapshotReceipt(**values))
        action.complete(summary="已保存本次查询的全部结果。", selected_artifact_id=snapshot.id)
        return receipt


def _compile(program, aliases, handles):
    """Resolve names only. The existing validated query path runs all user calculations."""
    query = parse_single_readonly_query(program, "duckdb").copy()
    if not isinstance(query, (exp.Select, exp.Union)) or sum(1 for _ in query.walk()) > 512:
        _deny("COMPUTE_SQL_REJECTED")
    local = {c.alias.casefold() for c in query.find_all(exp.CTE)}
    names = set(aliases)
    if names & local or "data" in names | local or any(w.args.get("recursive") for w in query.find_all(exp.With)):
        _deny("COMPUTE_ALIAS_INVALID")
    for table in query.find_all(exp.Table):
        if (not isinstance(table.this, exp.Identifier) or table.db or table.catalog
                or table.name.casefold() not in names | local):
            _deny("COMPUTE_TABLE_UNAVAILABLE")

    # An unused WITH clause must not count as a dependency.
    used = set()
    visited = set()

    def visit(scope):
        if scope is None or id(scope) in visited:
            return
        visited.add(id(scope))
        for _, source in scope.selected_sources.values():
            if isinstance(source, Scope):
                visit(source)
            elif isinstance(source, exp.Table):
                used.add(source.name.casefold())
        for child in scope.set_operation_scopes + scope.subquery_scopes:
            visit(child)

    visit(build_scope(query))
    if used != names:
        _deny("COMPUTE_UNUSED_INPUT")
    definitions = []
    for i, (alias, parent) in enumerate(zip(aliases, handles, strict=True)):
        fields = [exp.column(f"v{i}_{j}").as_(col.name, quoted=True) for j, col in enumerate(parent.columns)]
        selection = exp.select(*fields).from_("main.data").where(exp.column("input_index").eq(i))
        definitions.append(exp.CTE(this=selection, alias=exp.TableAlias(this=exp.to_identifier(alias, quoted=True))))
    prior = query.args.get("with_")
    query.set("with_", exp.With(expressions=definitions + (prior.expressions if prior else [])))
    compiled = query.sql(dialect="duckdb", comments=False)
    guard, _ = guardrail_check_with_ast(compiled, "duckdb", streaming=True)
    if guard["result"] == "reject":
        raise DlcOperationError(code="COMPUTE_SQL_REJECTED", status_code=409,
                                message="请检查 DuckDB SELECT 投影、嵌套层数和只读表达式。")
    validate_workbook_query(guard["safeSql"])
    return compiled, sha256(guard["safeSql"].encode()).hexdigest()


def _stage_bundle(path, handles, checkpoint):
    """Copy immutable typed windows in DuckDB. No model SQL or Python row conversion."""
    columns = [WorkbookColumn(name="input_index", type="INTEGER", source_column=None)]
    width = 1 + sum(len(parent.columns) for parent in handles)
    count = sum(parent.row_count for parent in handles)
    if width > MAX_DATASET_COLUMNS:
        _deny("COMPUTE_INPUT_LIMIT")
    # Reserve a 16-byte slot plus validity per cell, including padded nulls.
    # Also charge the uncompressed variable payload before writing anything.
    total = count * width * 17
    selections = []
    with snapshot_writer(path, checkpoint, inputs=handles) as db:
        for i, parent in enumerate(handles):
            checkpoint()
            table = f"src{i}.main.data"
            description = db.execute(f"SELECT * FROM {table} LIMIT 0").description
            names, types = capture_schema(description, "duckdb", native_copy=True)
            extra = [] if isinstance(parent.source, ManagedDatasetSource) else ["__source_row"]
            if (names != [c.name for c in parent.columns] + extra
                    or types[:len(parent.columns)] != [c.type for c in parent.columns]):
                _deny("COMPUTE_INPUT_CHANGED")
            fields = [f"{i} AS input_index"]
            for j, col in enumerate(parent.columns):
                quoted = '"' + col.name.replace('"', '""') + '"'
                name = f"v{i}_{j}"
                fields.append(f"{quoted} AS {name}")
                columns.append(WorkbookColumn(name=name, type=col.type, source_column=None))
            actual, payload = measure_payload(db, table, parent.columns)
            if actual != parent.row_count:
                _deny("COMPUTE_INPUT_CHANGED")
            total += payload
            if total > MAX_DATASET_BYTES:
                _deny("COMPUTE_INPUT_LIMIT")
            selections.append(f"SELECT {', '.join(fields)} FROM {table}")
        checkpoint()
        db.execute("CREATE TABLE main.data AS " + " UNION ALL BY NAME ".join(selections))
    return tuple(columns), count


def prepare_compute_bundle(store, data, handles, *, cancelled):
    """Check and bind exact inputs; no user-authored code runs at this stage."""
    if len(handles) != len(data.inputs) or not handles:
        _deny("COMPUTE_INPUT_UNAVAILABLE")
    owner = handles[0].project_id, handles[0].session_id
    aliases = [item.alias for item in data.inputs]
    if len(set(aliases)) != len(aliases) or len({item.database_id for item in data.inputs}) != len(aliases):
        _deny("COMPUTE_ALIAS_INVALID")
    if any(
        (h.project_id, h.session_id) != owner or item.database_id != h.id
        or item.resource_version != h.scope_version or isinstance(h.source, ComputeBundleSource)
        for item, h in zip(data.inputs, handles, strict=True)
    ):
        _deny("COMPUTE_INPUT_UNAVAILABLE")
    sql, fingerprint = _compile(data.program, aliases, handles)
    source = ComputeBundleSource(
        language="sql", policy="bounded-duckdb.v2",
        program_sha256=sha256(data.program.encode()).hexdigest(), executed_sha256=fingerprint,
        duckdb_version=duckdb.__version__, sqlglot_version=sqlglot.__version__,
        inputs=tuple(ComputeInputBinding(
            alias=alias, resource=ResourceScopeRef(kind=DATABASE, id=h.id, version=h.scope_version),
            input_rows=h.row_count, input_sha256=h.file_sha256,
        ) for alias, h in zip(aliases, handles, strict=True)),
    )
    bundle = publish_dataset(
        store, source, identity=source.output_version(*owner),
        project_id=owner[0], session_id=owner[1], label="多源输入",
        stage=lambda path, checkpoint: _stage_bundle(path, handles, checkpoint), cancelled=cancelled,
        compute_program=data.program,
    )
    return bundle, sql


def bound_program(store, ref):
    try:
        bundle = store.resolve(ref)
        if (not isinstance(bundle, FileDatasetHandle) or not isinstance(bundle.source, ComputeBundleSource)
                or not bundle.compute_program):
            raise ValueError
        inputs = bundle.source.inputs
        sql, fingerprint = _compile(bundle.compute_program, [item.alias for item in inputs],
                                    [store.resolve(item.resource) for item in inputs])
        if fingerprint != bundle.source.executed_sha256:
            raise ValueError
        return sql, fingerprint
    except (DlcOperationError, KeyError, ValueError, OSError, RecursionError, SqlglotError) as exc:
        raise ToolInputError("Use a current dataset_compose output ID with its original inputs.") from exc


class ComposeInput(ToolInputModel):
    database_ids: list[Identifier] = Field(min_length=1, max_length=4)
    aliases: list[Identifier] | None = Field(default=None, min_length=1, max_length=4,
        description="Optional ordered SQL names, e.g. the input IDs in a .flow.json node.")
    parameters: dict[str, str | int | bool | float | None] = Field(default_factory=dict,
        description="Scalar $name parameters for a DuckDB flow SELECT. Never include credentials.")
    sql: str | None = Field(default=None, min_length=1, max_length=8192)
    left_columns: list[Identifier] | None = Field(default=None, min_length=1, max_length=8)
    right_columns: list[Identifier] | None = Field(default=None, min_length=1, max_length=8)


class ComposeOutput(ToolOutputModel):
    database_id: str
    resource_version: str
    inputs: tuple[NamedInput, ...]
    input_rows: list[int]
    input_columns: dict[str, list[str]]


class DatasetComposeTool(BaseTool[ComposeInput, ComposeOutput]):
    name = "dataset_compose"
    group = "query"
    description = (
        "Bind 1-4 distinct prepared file or dataset_materialize IDs from this session, in order as s1,s2,... or supplied aliases. "
        "Supply left_columns and right_columns for two-input key overlap and fanout, OR one DuckDB SELECT "
        "using the original column names on each alias. Each alias is a separate relation. Only captured rows "
        "are compared. Binding does not validate SQL. Check input_columns and pass only the returned database_id "
        "and prepared=true to sql_validate, then sql_execute_readonly."
    )
    input_model = ComposeInput
    output_model = ComposeOutput
    policy = ToolPolicy(risk_level="safe")
    execution = ToolExecutionSpec(
        backend="isolated_process", timeout_seconds=45, recovery="retry_safe",
        capabilities=("filesystem_read", "filesystem_write"),
        required_resources=(ToolResourceRequirement(kind=DATABASE, selector_field="database_ids"),),
    )
    semantics = ToolSemanticSpec(produces=("dbfox.data.dataset",))
    presentation = ToolPresentation(title="绑定跨来源查询输入", category="query")

    def __init__(self, store):
        self._store = store

    def workspace_tools(self):
        # Constructed only by the product composition root with both owners installed.
        from .parquet_exchange import DatasetExchangeTool
        from .project_table import ProjectTableReadTool
        return DatasetExchangeTool(self._store), ProjectTableReadTool()

    def run(self, tool_input: ComposeInput, context: ExtensionToolRunContext) -> ComposeOutput:
        parents = []
        for uid in tool_input.database_ids:
            ref, handle = select_database(context, uid)
            if not isinstance(handle, FileDatasetHandle) or handle.id != ref.id or handle.scope_version != ref.version:
                raise ToolInputError("Use authorized prepared files or materialized snapshots.")
            parents.append(handle)
        program = tool_input.sql
        left, right = tool_input.left_columns, tool_input.right_columns
        try:
            if tool_input.aliases and len(tool_input.aliases) != len(parents):
                raise ToolInputError("Use exactly one alias per input.")
            if program is None and left and right and not tool_input.aliases and not tool_input.parameters:
                program = dataset_profile_sql(parents, KeyProfile(
                    left=ProfileKey(table="s1", columns=left), right=ProfileKey(table="s2", columns=right)))
            elif not program or left or right:
                raise ToolInputError("Supply SQL alone or both ordered key lists.")
            elif tool_input.parameters:
                from .engineering import bind_parameters
                program = bind_parameters(program, tool_input.parameters, "duckdb")
            request = ComputeRequest(inputs=tuple(
                NamedInput(alias=tool_input.aliases[i-1] if tool_input.aliases else f"s{i}", database_id=h.id, resource_version=h.scope_version)
                for i, h in enumerate(parents, 1)
            ), program=program, language="sql")
            bundle, _ = prepare_compute_bundle(self._store, request, parents, cancelled=context.is_cancelled)
        except (DlcOperationError, ValueError, KeyError, OSError, RecursionError, SqlglotError, duckdb.Error) as exc:
            raise ToolInputError("Check input scope, dataset limits, keys and SELECT references to s1,s2,...") from exc
        return ComposeOutput(database_id=bundle.id, resource_version=bundle.scope_version,
                             inputs=request.inputs, input_rows=[h.row_count for h in parents],
                             input_columns={i.alias: [c.name for c in h.columns]
                                            for i, h in zip(request.inputs, parents, strict=True)})

    def project_observation(self, *, status, output, artifacts):
        if status != "success":
            return ToolObservationProjection(summary="多源输入绑定失败。")
        return ToolObservationProjection(summary="已绑定输入数据集，待 sql_validate(prepared=true) 校验。", facts=output)


def compute_operations(store):
    def capture(data, context):
        handle = store.resolve_project_database(context.project_id, data.database_id)
        if (handle.scope_version != data.resource_version or handle.dialect not in {"sqlite", "postgresql", "mysql"}
                or not handle.is_read_only or handle.environment not in {"dev", "test"}):
            _deny("COMPUTE_INPUT_UNAVAILABLE")
        return _snapshot(store, context, handle, data.sql)

    def compute(data, context):
        # No fallback to a subprocess, eval, a fixed recipe or the host user shell.
        if data.language != "sql":
            raise DlcOperationError(code="COMPUTE_RUNTIME_UNAVAILABLE", status_code=409,
                                    message="尚无通过验证的 Python 隔离环境，本次未执行。")
        aliases = [item.alias for item in data.inputs]
        if len(set(aliases)) != len(aliases) or len({item.database_id for item in data.inputs}) != len(aliases):
            _deny("COMPUTE_ALIAS_INVALID")
        requested = tuple(RequestedResourceRef(kind=DATABASE, id=item.database_id) for item in data.inputs)
        with context.require_action_runs().start(
            title="绑定计算输入", question="核验本次多源计算的私有输入版本",
            requested_resources=requested, session_id=context.session_id,
        ) as action:
            handles = [_authorized(store, context, ref) for ref in data.inputs]
            bundle, sql = prepare_compute_bundle(store, data, handles, cancelled=context.is_cancelled)
            action.complete(summary="已核验并冻结输入版本。")
        return _snapshot(store, context, bundle, sql)

    def listing(data, context):
        matches = []
        search = data.search.casefold().strip()
        for descriptor in store.session_file_datasets(context):
            handle = store.get_file_dataset(descriptor.id)
            if handle is None or isinstance(handle.source, ComputeBundleSource):
                continue
            if search and not any(search in value.casefold() for value in (
                handle.display_name, handle.id, *(column.name for column in handle.columns)
            )):
                continue
            matches.append(handle)
        matches.sort(key=lambda item: (item.created_at, item.id), reverse=True)
        page = matches[data.offset:data.offset + 30]
        capture_sources = []
        for descriptor in store.list_resources(context.project_id):
            handle = store.resolve_project_database(context.project_id, descriptor.id)
            if (isinstance(handle, DatabaseHandle) and handle.dialect in {"sqlite", "postgresql", "mysql"}
                    and handle.is_read_only and handle.environment in {"dev", "test"}):
                capture_sources.append(CaptureSource(dialect=handle.dialect, database_id=handle.id,
                    resource_version=handle.scope_version, name=descriptor.name))
        return DatasetList(
            datasets=tuple(DatasetSummary(database_id=h.id, resource_version=h.scope_version,
                name=h.display_name, row_count=h.row_count, columns=h.columns[:30],
                column_count=len(h.columns), created_at=h.created_at,
                has_program=isinstance(h.source, ComputeResultSource)) for h in page),
            capture_sources=tuple(capture_sources[:100]),
            next_offset=data.offset + len(page) if len(matches) > data.offset + len(page) else None,
        )

    def describe(data, context):
        handle = _authorized(store, context, data)
        return DatasetDescription(database_id=handle.id, resource_version=handle.scope_version,
            name=handle.display_name, row_count=handle.row_count, columns=handle.columns,
            column_count=len(handle.columns), created_at=handle.created_at, sha256=handle.file_sha256,
            has_program=isinstance(handle.source, ComputeResultSource),
            input_versions=(handle.source.computation.inputs if isinstance(handle.source, ComputeResultSource)
                            else handle.source.inputs if isinstance(handle.source, (ParquetExchangeSource, FlowPythonSource, PythonExchangeSource)) else ()),
            python_execution=(handle.source.verification
                              if isinstance(handle.source, (FlowPythonSource, PythonExchangeSource, ParquetExchangeSource)) else None),
        )

    def program(data, context):
        handle = _authorized(store, context, data)
        if not isinstance(handle.source, ComputeResultSource):
            _deny("COMPUTE_PROGRAM_UNAVAILABLE")
        bundle = store.resolve(handle.source.resource)
        return SavedProgram(job_id=handle.source.job_id(), source=handle.source, program=bundle.compute_program)

    def operation(name, request, response, handler, capabilities, *, max_output_bytes=1_048_576):
        def invoke(data, context):
            if not context.project_id or not context.session_id:
                _deny()
            try:
                return handler(data, context)
            except (ToolInputError, KeyError, ValueError, OSError, TimeoutError, RecursionError, duckdb.Error, SqlglotError):
                # Never echo driver errors, SQL literals, filenames or source rows.
                _deny()

        return DlcOperationSpec(name=name, input_model=request, output_model=response, handler=invoke,
                                scope="session", capabilities=capabilities, max_output_bytes=max_output_bytes)

    from .analysis_plans import plan_operations
    from .engineering import flow_operations

    write = ("filesystem_read", "filesystem_write")
    return (
        *flow_operations(store, capture, compute, operation),
        *plan_operations(store, compute, operation),
        operation("datasets.list", DatasetListRequest, DatasetList, listing, ("filesystem_read",)),
        operation("datasets.capture", CaptureRequest, SnapshotReceipt, capture, write),
        operation("datasets.compute", ComputeRequest, ComputeReceipt, compute, write),
        operation("datasets.describe", DatasetRef, DatasetDescription, describe, ("filesystem_read",)),
        operation("datasets.program", DatasetRef, SavedProgram, program, ("filesystem_read",)),
    )
