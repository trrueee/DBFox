"""Session data programs. User SQL only runs through Data's existing Artifact chain."""
from __future__ import annotations

from hashlib import sha256
from sys import getsizeof
from typing import Literal

import duckdb
import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import build_scope, Scope

from dbfox_dlc_api import (
    BaseModel, ConfigDict, DlcOperationError, DlcOperationSpec, Field,
    RequestedResourceRef, ResourceScopeRef, ToolInputError,
)

from .artifact_contracts import SQL_ARTIFACT_TYPE, RESULT_VIEW_ARTIFACT_TYPE, SNAPSHOT_ARTIFACT_TYPE
from .contracts import (
    ComputeBundleSource, ComputeInputBinding, ComputeResultSource, FileDatasetHandle,
    ManagedDatasetSource, ResultDatasetSource, WorkbookColumn,
)
from .dataset_limits import MAX_DATASET_BYTES, MAX_DATASET_CELLS, MAX_DATASET_COLUMNS, MAX_DATASET_ROWS
from .dataset_materialization import _capture, publish_capture
from .resource_kind import DATABASE_RESOURCE_KIND as DATABASE
from .sql.guardrail import guardrail_check
from .sql.readonly_query import parse_single_readonly_query
from .sql.result_limits import MAX_ROWS
from .workbook_query import open_workbook_query, validate_workbook_query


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
    inputs: tuple[NamedInput, ...] = Field(min_length=2, max_length=4)
    language: Literal["sql", "python"]
    program: str = Field(min_length=1, max_length=8192)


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
        title="数据集计算", question="执行并保存已校验的查询窗口",
        requested_resources=(RequestedResourceRef(kind=DATABASE, id=handle.id),),
        session_id=context.session_id,
    ) as action:
        check = action.invoke("sql_validate", {"database_id": handle.id, "sql": sql})
        if (check.status != "success" or not check.output.get("can_execute")
                or check.output.get("requires_confirmation")):
            _deny("COMPUTE_SQL_REJECTED")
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
        if dataset.row_count >= MAX_ROWS:
            messages.append("已达到 SQL 窗口上限；此版本仅代表已捕获的范围，不保证源表完整。")
        values = dict(
            session_id=dataset.session_id, project_id=dataset.project_id, run_id=action.run_id,
            sql_artifact_id=validation.id, result_artifact_id=result.id, snapshot_artifact_id=snapshot.id,
            database_id=dataset.id, resource_version=dataset.scope_version, columns=dataset.columns,
            sha256=dataset.file_sha256, row_count=dataset.row_count, captured_at=dataset.created_at,
            messages=tuple(messages),
        )
        receipt = (ComputeReceipt(**values, job_id=dataset.source.job_id(), source=dataset.source)
                   if bundle else SnapshotReceipt(**values))
        action.complete(summary="已保存本次查询窗口。", selected_artifact_id=snapshot.id)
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
    guard = guardrail_check(compiled, "duckdb")
    if guard["result"] == "reject":
        _deny("COMPUTE_SQL_REJECTED")
    validate_workbook_query(guard["safeSql"])
    return compiled, sha256(guard["safeSql"].encode()).hexdigest()


def _pack(handles, checkpoint):
    """Sparse typed union of full frozen input windows; never a join or schema guess."""
    columns = [WorkbookColumn(name="input_index", type="INTEGER", source_column=None)]
    rows = []
    total = 0
    width = 1 + sum(len(parent.columns) for parent in handles)
    count = sum(parent.row_count for parent in handles)
    if width > MAX_DATASET_COLUMNS or count > MAX_DATASET_ROWS or count * width > MAX_DATASET_CELLS:
        _deny("COMPUTE_INPUT_LIMIT")
    for i, parent in enumerate(handles):
        checkpoint()
        # Only a server-constant projection over a hash-checked, read-only file.
        with open_workbook_query(parent) as db:
            fields, records = _capture(db.execute("SELECT * FROM main.data"), "duckdb", checkpoint)
        extra = 0 if isinstance(parent.source, ManagedDatasetSource) else 1
        if (len(records) != parent.row_count or len(fields) != len(parent.columns) + extra
                or [(c.name, c.type) for c in fields[:len(parent.columns)]]
                != [(c.name, c.type) for c in parent.columns]
                or (extra and fields[-1].name != "__source_row")):
            _deny("COMPUTE_INPUT_CHANGED")
        start = len(columns)
        columns.extend(WorkbookColumn(name=f"v{i}_{j}", type=col.type, source_column=None)
                       for j, col in enumerate(parent.columns))
        for record in records:
            checkpoint()
            row = ((i,) + (None,) * (start - 1) + record[:len(parent.columns)] + (None,) * (width - len(columns)))
            total += getsizeof(row) + sum(getsizeof(v) for v in record)
            if total > MAX_DATASET_BYTES:
                _deny("COMPUTE_INPUT_LIMIT")
            rows.append(row)
    return tuple(columns), rows


def compute_operations(store):
    def capture(data, context):
        handle = store.resolve_project_database(context.project_id, data.database_id)
        if (handle.scope_version != data.resource_version or handle.dialect != "sqlite"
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
            sql, fingerprint = _compile(data.program, aliases, handles)
            source = ComputeBundleSource(
                language="sql", policy="bounded-duckdb.v1",
                program_sha256=sha256(data.program.encode()).hexdigest(), executed_sha256=fingerprint,
                duckdb_version=duckdb.__version__, sqlglot_version=sqlglot.__version__,
                inputs=tuple(ComputeInputBinding(
                    alias=alias, resource=ResourceScopeRef(kind=DATABASE, id=h.id, version=h.scope_version),
                    input_rows=h.row_count, input_sha256=h.file_sha256,
                ) for alias, h in zip(aliases, handles, strict=True)),
            )
            bundle = publish_capture(
                store, source, identity=source.output_version(context.project_id, context.session_id),
                project_id=context.project_id, session_id=context.session_id, label="多源输入",
                capture=lambda checkpoint: _pack(handles, checkpoint), cancelled=lambda: False,
                compute_program=data.program,
            )
            action.complete(summary="已核验并冻结输入版本。")
        return _snapshot(store, context, bundle, sql)

    def program(data, context):
        handle = _authorized(store, context, data)
        if not isinstance(handle.source, ComputeResultSource):
            _deny("COMPUTE_PROGRAM_UNAVAILABLE")
        bundle = store.resolve(handle.source.resource)
        return SavedProgram(job_id=handle.source.job_id(), source=handle.source, program=bundle.compute_program)

    def operation(name, request, response, handler, capabilities):
        def invoke(data, context):
            if not context.project_id or not context.session_id:
                _deny()
            try:
                return handler(data, context)
            except (ToolInputError, KeyError, ValueError, OSError, TimeoutError, RecursionError, duckdb.Error, SqlglotError):
                # Never echo driver errors, SQL literals, filenames or source rows.
                _deny()

        return DlcOperationSpec(name=name, input_model=request, output_model=response, handler=invoke,
                                scope="session", capabilities=capabilities)

    write = ("filesystem_read", "filesystem_write")
    return (
        operation("datasets.capture", CaptureRequest, SnapshotReceipt, capture, write),
        operation("datasets.compute", ComputeRequest, ComputeReceipt, compute, write),
        operation("datasets.program", DatasetRef, SavedProgram, program, ("filesystem_read",)),
    )
