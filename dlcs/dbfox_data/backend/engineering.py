"""Analysis flows compose authorized windows. The host supervises local Python."""
from datetime import UTC, datetime
from hashlib import sha256
import json
from time import monotonic
from typing import Literal
from uuid import uuid4

import duckdb
from sqlglot import exp
from sqlglot.errors import SqlglotError
from dbfox_dlc_api import DlcOperationError, Field, ToolInputError

from .contracts import (ComputeBundleSource, FileDatasetHandle, FlowPythonSource, ParquetExchangeSource,
                        PythonExchangeSource, ReconciledDatasetSource, ResultDatasetSource)
from .dataset_compute import (CaptureRequest, ComputeRequest, DatasetRef, NamedInput, _Request,
                              _authorized, _deny)
from .duckpad_graph import reachable, topological
from .flow_compute import ImportFile, execute_python, prepare_file
from .flow_links import Links, direct_group_columns, projected_group_key, suggest, _project
from .key_profile import dataset_profile_sql
from .sensitivity import is_sensitive_name
from .sql.parser import normalize_dialect
from .sql.result_limits import MAX_ROWS
from .sql.row_serializer import serialize_rows
from .sql.readonly_query import parse_single_readonly_query
from .tool_contracts import KeyProfile, ProfileKey
from .workbook_query import WorkbookQueryError, open_workbook_query


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS engineering_runs (
        id TEXT PRIMARY KEY, project_id TEXT NOT NULL, session_id TEXT NOT NULL,
        flow TEXT NOT NULL, report TEXT NOT NULL)""")
    db.execute("""CREATE INDEX IF NOT EXISTS engineering_owner
                  ON engineering_runs(session_id, project_id, flow)""")


class FlowKey(_Request):
    flow: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")


class Step(_Request):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")
    kind: Literal["source", "dataset", "sql", "check", "profile", "python"]
    inputs: list[str] = Field(max_length=4)
    code: str = Field(default="", max_length=8192)
    database_id: str = ""
    resource_version: str = ""
    keys: list[tuple[str, str]] = Field(default_factory=list, max_length=8)
    grain: str = Field(default="", max_length=512)
    x: float = Field(allow_inf_nan=False)
    y: float = Field(allow_inf_nan=False)


class LinkRequest(_Request):
    sources: tuple[Step, Step]


class Flow(FlowKey):
    version: Literal[1]
    nodes: list[Step] = Field(min_length=1)
    params: dict[str, str | int | bool | float | None]


class RunFlow(_Request):
    definition: Flow
    reviewed: dict[str, str] = Field(default_factory=dict)
    file_sha: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    target: str | None = None
    resume: str | None = None


class GrainCheck(_Request):
    fields: list[str]
    basis: list[str]
    missing: int
    duplicate_rows: int
    distinct: int
    quartiles: list[str] | None = None


class Result(_Request):
    grain_checks: list[GrainCheck] = Field(default_factory=list)
    id: str
    inputs: list[str]
    status: Literal["success", "cached", "failed", "blocked", "waiting", "review"]
    signature: str
    output: DatasetRef | None = None
    artifact: str | None = None
    query_result: str | None = None
    rows: int | None = None
    error: str | None = None
    warnings: list[str] = Field(default_factory=list)
    grouping: list[str] = Field(default_factory=list)
    time_grain: list[str] = Field(default_factory=list)
    limited: bool = False
    ms: int = 0


class Activity(_Request):
    pass


class Comparison(_Request):
    base_run: str
    changed_nodes: list[str]
    previous_errors: dict[str, str]
    unchanged_checks_now_empty: list[str] = Field(default_factory=list)


class Report(_Request):
    model_config = {**_Request.model_config, "frozen": False}
    flow: str = ""
    actor: Literal["pi", "user"] = "user"
    file_sha: str | None = None
    running: str | None = None
    cancelled: bool = False
    id: str
    started: str
    target: str | None
    revision: str
    planned: int
    results: list[Result]
    comparison: Comparison | None = None


class History(_Request):
    runs: list[Report]


class Preview(DatasetRef):
    sort_by: str | None = None
    descending: bool = False
    fields: list[str] = Field(default_factory=list, max_length=8)
    subset: Literal["all", "missing", "duplicate"] = "all"
    offset: int = Field(default=0, ge=0)


class Sample(_Request):
    stats: GrainCheck | None = None
    matched: int
    columns: list[tuple[str, str]]
    rows: list[list[str | None]]
    total: int


def _measure(db, handle, fields, basis, *, distribution=True):
    """Identifiers only from this immutable schema. Null tuples never count as duplicates."""
    schema = {col.name: col.type for col in handle.columns}
    if not fields or len(set(fields)) != len(fields) or not set(fields) <= schema.keys():
        _deny("FLOW_CHECK_SCHEMA_AND_CODE")
    names = ['"' + name.replace('"', '""') + '"' for name in fields]
    nulls = " OR ".join(f"{name} IS NULL" for name in names)
    key = ", ".join(names)
    distinct, valid, duplicates = db.execute(f"""
        SELECT count(*), coalesce(sum(n), 0), coalesce(sum(n) FILTER (WHERE n > 1), 0)
        FROM (SELECT count(*) n FROM main.data WHERE NOT ({nulls}) GROUP BY {key})
    """).fetchone()
    quantiles = None
    if (distribution and valid and len(names) == 1
            and schema[fields[0]].split("(")[0] in {"DECIMAL","INTEGER","BIGINT","SMALLINT","DOUBLE","FLOAT",
                                                     "DATE","TIMESTAMP","TIMESTAMP WITH TIME ZONE"}):
        values = db.execute(f"SELECT quantile_disc({key}, [0.0,0.25,0.5,0.75,1.0]) FROM main.data").fetchone()[0]
        quantiles = [str(x) for x in values]
    stats = GrainCheck(fields=list(fields), basis=basis, distinct=distinct, missing=handle.row_count-valid,
                       duplicate_rows=duplicates, quartiles=quantiles)
    return stats, {
        "all": ("", handle.row_count),
        "missing": (f"WHERE {nulls}", stats.missing),
        "duplicate": (f"WHERE NOT ({nulls}) QUALIFY count(*) OVER (PARTITION BY {key}) > 1", duplicates),
    }


def _inherited_keys(step, parents):
    """Follow only an unambiguous, direct projection. Repeated rows may be intentional."""
    query = parse_single_readonly_query(step.code, "duckdb")
    if key := projected_group_key(query):
        yield "group_by", key
    if not isinstance(query, exp.Select) or query.args.get("with_"):
        return
    tables = [query.args["from_"].this] if query.args.get("from_") else []
    tables.extend(j.this for j in query.args.get("joins", ()))
    for table in tables:
        if not isinstance(table, exp.Table):
            continue
        parent = next((p for p in parents if p.id == table.name), None)
        if parent is None:
            continue
        mapping = {}
        for item in query.expressions:
            col = item.this if isinstance(item, exp.Alias) else item
            if isinstance(col, exp.Column) and (col.table == table.alias_or_name or
                                                (not col.table and len(tables) == 1)):
                mapping[col.name] = item.alias_or_name
        for check in parent.grain_checks:
            if check.basis == ["previous_group"]:
                continue  # Comparison with an earlier program stays local to this revision.
            if mapping.keys() >= set(check.fields):
                yield f"input/{parent.id}", tuple(mapping[k] for k in check.fields)


def _grain_checks(store, context, step, ref, parents, previous):
    # Replay the candidate, never the saved prose. Applicability remains a business judgement.
    if step.kind == "source":
        candidates = _project(store, context.project_id, step, grain=True) or []
    else:
        candidates = list(_inherited_keys(step, parents))
    if previous and not previous.limited:
        # Only the explicitly selected run, same node and complete field set.
        # Never restore expired catalog keys or use historical counts as proof.
        current = {frozenset(fields) for _, fields in candidates}
        for check in previous.grain_checks:
            if "group_by" in check.basis and frozenset(check.fields) not in current:
                candidates.append(("previous_group", tuple(check.fields)))
    if not candidates:
        return []
    groups = {}
    for kind, fields in candidates:
        groups.setdefault(fields, set()).add(kind)
    handle = _authorized(store, context, ref)
    with open_workbook_query(handle) as db:
        return [_measure(db, handle, keys, sorted(basis), distribution=False)[0]
                for keys, basis in groups.items() if set(keys) <= {c.name for c in handle.columns}]


def _digest(obj):
    return sha256(json.dumps(obj, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _signature(step, params, refs):
    # Dynamic Python can inspect any parameter. Keep the existing cache identity.
    used = params if step.kind == "python" or (
        step.kind in {"source", "sql", "check"} and any(c in step.code for c in "$?:@")
    ) else {}
    return _digest([step.model_dump(exclude={"x", "y"}), used,
                    [ref.model_dump() if ref else None for ref in refs]])


def _compare(previous, steps, params):
    """Hold earlier input references fixed to separate edits from recomputation."""
    prior = {result.id: result for result in previous.results}
    changed = []
    for step in steps:
        old = prior.get(step.id)
        if old is None:
            continue
        if (old.inputs != step.inputs or any(key not in prior for key in step.inputs)
                or old.signature != _signature(step, params, [prior[key].output for key in step.inputs])):
            changed.append(step.id)
    return Comparison(base_run=previous.id, changed_nodes=changed,
                      previous_errors={item.id: item.error for item in previous.results
                                       if item.error and item.status in ("failed", "review")})


def _sql(step, params, dialect="duckdb"):
    return bind_parameters(step.code, params, dialect)


def bind_parameters(code, params, dialect):
    tree = parse_single_readonly_query(code, dialect).copy()
    slots = [(slot, slot.name) for slot in tree.find_all(exp.Placeholder)]
    if dialect == "sqlite":
        # SQLGlot represents SQLite's unquoted $name as a Column. Do not
        # touch literals, quoted identifiers, comments or qualified columns.
        slots.extend((slot, slot.name[1:]) for slot in tree.find_all(exp.Column)
                     if slot.name.startswith("$") and not slot.table and isinstance(slot.this, exp.Identifier)
                     and not slot.this.args.get("quoted"))
    if not slots:
        return code
    for slot, name in slots:
        if name not in params:
            _deny("FLOW_MISSING_PARAMETER")
        slot.replace(exp.convert(params[name]))
    return tree.sql(dialect=normalize_dialect(dialect))


def grouping_evidence(step, dialect="duckdb"):
    """Report explicit group columns, never infer entities from a metric alias."""
    if step.kind not in {"source", "sql", "check"}:
        return []
    tree = parse_single_readonly_query(step.code, dialect)
    groups = []
    for query in tree.find_all(exp.Select):
        columns = direct_group_columns(query)
        if not columns:
            continue
        owner = query.parent
        scope = step.id if query is tree else step.id + "/" + (
            owner.alias if isinstance(owner, exp.CTE) else "subquery")
        groups.append(scope + " · " + ", ".join(column.name for column in columns))
    return groups


def temporal_evidence(step, dialect="duckdb"):
    """Expose time bucketing without publishing SQL literals or inferring event meaning."""
    if step.kind not in {"source", "sql", "check"}:
        return []
    tree = parse_single_readonly_query(step.code, dialect)
    groups = {}
    for expr in tree.find_all(exp.Date, exp.Cast, exp.DateTrunc, exp.TimestampTrunc):
        if isinstance(expr, exp.Cast) and not expr.is_type("DATE"):
            continue
        unit = "DAY"
        if isinstance(expr, (exp.DateTrunc, exp.TimestampTrunc)):
            unit = expr.text("unit").upper()
            if unit not in {"YEAR", "QUARTER", "MONTH", "WEEK", "DAY", "HOUR", "MINUTE", "SECOND"}:
                continue
        owner = expr.find_ancestor(exp.Alias, exp.Where, exp.Group, exp.Join, exp.Having, exp.Select)
        target = owner.alias if isinstance(owner, exp.Alias) else owner.key if owner else "query"
        for column in expr.find_all(exp.Column):
            if column.find_ancestor(exp.Select) is expr.find_ancestor(exp.Select):
                groups.setdefault((target, unit), set()).add(column.name)
    return [f"{step.id}.{target} · {unit} ← {', '.join(sorted(names))}"
            for (target, unit), names in groups.items()]


def _windowed(store, handle):
    """A newly selected derived input retains the limits of its ancestors."""
    pending, seen = [handle], set()
    while pending:
        current = pending.pop()
        if current.id in seen:
            continue
        seen.add(current.id)
        source = current.source
        if isinstance(source, ResultDatasetSource) and not source.unwindowed and current.row_count >= MAX_ROWS:
            return True
        if isinstance(source, (ComputeBundleSource, FlowPythonSource, ParquetExchangeSource, PythonExchangeSource)):
            pending.extend(store.resolve(item.resource) for item in source.inputs)
        elif isinstance(source, (ResultDatasetSource, ReconciledDatasetSource)):
            parent = store.resolve(source.resource)
            if isinstance(parent, FileDatasetHandle):
                pending.append(parent)
    return False


def _plan(flow, target):
    nodes = {step.id: step for step in flow.nodes}
    if len(nodes) != len(flow.nodes) or target is not None and target not in nodes:
        _deny("FLOW_INVALID_ID")
    edges = []
    for step in nodes.values():
        if len(set(step.inputs)) != len(step.inputs) or not nodes.keys() >= set(step.inputs):
            _deny("FLOW_INVALID_INPUT")
        edges.extend(dict(source=source, target=step.id) for source in step.inputs)
    try:
        order = topological(nodes, edges)
    except ValueError:
        raise DlcOperationError(code="FLOW_CYCLE", message="流程存在循环依赖，请断开回路。") from None
    selected = reachable([target], edges, True) if target else nodes.keys()
    return [nodes[key] for key in order if key in selected]


def flow_operations(store, capture, compute, operation):
    def sample(req, context):
        handle = _authorized(store, context, req)
        # Fixed paging over a re-authorized materialization. No user expressions.
        with open_workbook_query(handle) as db:
            stats, clause, matched = None, "", handle.row_count
            if req.fields:
                hidden = context.invocation_id.startswith("pi_") and any(map(is_sensitive_name, req.fields))
                stats, choices = _measure(db, handle, req.fields, ["snapshot"], distribution=not hidden)
                clause, matched = choices[req.subset]
            elif req.subset != "all":
                _deny("FLOW_KEYS_REQUIRED")
            # Number before QUALIFY reshuffles duplicate groups. The ordinal
            # also breaks ties when the snapshot itself has a "rowid" column.
            names = [c.name for c in handle.columns]
            ordering = []
            if req.sort_by is not None:
                if req.sort_by not in names or (
                        context.invocation_id.startswith("pi_") and is_sensitive_name(req.sort_by)):
                    _deny("FLOW_CHECK_SCHEMA_AND_CODE")
                direction = "DESC" if req.descending else "ASC"
                ordering.append(f"{names.index(req.sort_by) + 1} {direction} NULLS LAST")
            ordering.append(str(len(names) + 1))
            projection = ", ".join('"' + name.replace('"', '""') + '"' for name in names)
            rows = db.execute(f"""
                SELECT * FROM (SELECT {projection}, row_number() OVER () FROM main.data)
                {clause} ORDER BY {", ".join(ordering)} LIMIT 25 OFFSET ?
            """, [req.offset]).fetchall()
        fields = [(c.name, c.type) for c in handle.columns]
        if context.invocation_id.startswith("pi_"):
            names = [name for name, _ in fields]
            sensitive = {name for name in names if is_sensitive_name(name)}
            page = serialize_rows([
                {name: "[已隐藏]" if name in sensitive and value is not None else value
                 for name, value in zip(names, row[:-1], strict=True)} for row in rows
            ], names, max_columns=len(names), max_cell_chars=128, max_response_bytes=16384)
            rows = [[row.get(name) for name in names] for row in page.rows]
        return Sample(columns=fields, total=handle.row_count, matched=matched, stats=stats,
                      rows=[[None if v is None else str(v)[:256] for v in row[:len(fields)]] for row in rows])

    def history(req, context):
        with store._connect() as db:
            rows = db.execute("""SELECT report FROM engineering_runs
                WHERE project_id=? AND session_id=? AND flow=? ORDER BY rowid DESC LIMIT 12""",
                              (context.project_id, context.session_id, req.flow))
            return History(runs=[Report.model_validate_json(row[0]) for row in rows])

    def activity(req, context):
        with store._connect() as db:
            row = db.execute("""SELECT report FROM engineering_runs WHERE project_id=? AND session_id=?
                                ORDER BY rowid DESC LIMIT 1""", (context.project_id, context.session_id)).fetchone()
            return History(runs=[Report.model_validate_json(row[0])] if row else [])

    def save(flow, report, context):
        with store._connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM retired_dataset_sessions WHERE id=?", (context.session_id,)).fetchone():
                _deny()
            db.execute("""INSERT INTO engineering_runs VALUES (?,?,?,?,?)
                       ON CONFLICT(id) DO UPDATE SET report=excluded.report""",
                       (report.id, context.project_id, context.session_id, flow, report.model_dump_json()))

    def evaluate(step, params, parents, context):
        needs_inputs = step.kind not in ("dataset", "source")
        if needs_inputs != bool(parents):
            _deny("FLOW_INPUT_COUNT")
        if step.kind == "dataset":
            ref = DatasetRef(database_id=step.database_id, resource_version=step.resource_version)
            handle = _authorized(store, context, ref)
            return dict(output=ref, rows=handle.row_count,
                        limited=_windowed(store, handle),
                        warnings=["只验证当前数据集中的行，核对其来源与捕获范围。"])
        dialect = "duckdb"
        if step.kind == "source":
            dialect = store.resolve_project_database(context.project_id, step.database_id).dialect
            receipt = capture(CaptureRequest(database_id=step.database_id, resource_version=step.resource_version,
                                             sql=_sql(step, params, dialect)), context)
        else:
            inputs = [NamedInput(alias=key, **ref.model_dump()) for key, ref in zip(step.inputs, parents, strict=True)]
            if step.kind == "python":
                if not step.database_id:
                    return execute_python(store, context, step, inputs, params)
                ref = DatasetRef(database_id=step.database_id, resource_version=step.resource_version)
                handle = _authorized(store, context, ref)
                src = handle.source
                if (not isinstance(src, PythonExchangeSource)
                        or src.program_sha256 != sha256(step.code.encode()).hexdigest()
                        or [(i.alias, i.resource.id, i.resource.version) for i in src.inputs] !=
                           [(i.alias, i.database_id, i.resource_version) for i in inputs]):
                    _deny("FLOW_PYTHON_CHANGED")
                return dict(output=ref, rows=handle.row_count, warnings=["外部 Python 结果，执行未经验证。"])
            if step.kind == "profile":
                if len(parents) != 2 or not step.keys:
                    _deny("FLOW_KEYS_REQUIRED")
                left, right = zip(*step.keys)
                inputs = [i.model_copy(update={"alias": f"s{n}"}) for n, i in enumerate(inputs, 1)]
                sql = dataset_profile_sql([_authorized(store, context, p) for p in parents],
                    KeyProfile(left=ProfileKey(table="s1", columns=list(left)),
                               right=ProfileKey(table="s2", columns=list(right))))
            else:
                sql = _sql(step, params)
            receipt = compute(ComputeRequest(inputs=tuple(inputs), program=sql, language="sql"), context)
        values = dict(output=DatasetRef(database_id=receipt.database_id, resource_version=receipt.resource_version),
                      grouping=grouping_evidence(step, dialect), time_grain=temporal_evidence(step, dialect),
                      rows=receipt.row_count, artifact=receipt.snapshot_artifact_id,
                      query_result=receipt.result_artifact_id, warnings=list(receipt.messages))
        if step.kind == "check" and receipt.row_count:
            values.update(status="failed", error="FLOW_VIOLATIONS")
        return values

    def run(req, context):
        flow = req.definition
        steps = _plan(flow, req.target)
        prior = {}
        comparison = None
        if req.resume:
            old = next((r for r in history(flow, context).runs if r.id == req.resume), None)
            if old is None:
                _deny("FLOW_HISTORY_UNAVAILABLE")
            comparison = _compare(old, steps, flow.params)
            prior = {item.id: item for item in old.results if item.status in ("success", "cached")}
        report = Report(id=uuid4().hex, flow=flow.flow, file_sha=req.file_sha, comparison=comparison,
                        actor="pi" if context.invocation_id.startswith("pi_") else "user",
                        started=datetime.now(UTC).isoformat(), target=req.target,
                        revision=_digest(flow.model_dump()), planned=len(steps), results=[])
        results = {}
        for step in steps:
            if context.is_cancelled():
                report.cancelled = True
                save(flow.flow, report, context)
                break
            report.running = step.id
            save(flow.flow, report, context)
            start = monotonic()
            parents = [results[key] for key in step.inputs]
            refs = [item.output for item in parents]
            signature = _signature(step, flow.params, refs)
            values = dict(id=step.id, inputs=step.inputs, signature=signature, status="success")
            cached = prior.get(step.id)
            try:
                if any(p.status not in ("success", "cached") for p in parents):
                    values.update(status="blocked", error="FLOW_UPSTREAM")
                elif cached and not cached.limited and cached.signature == signature and cached.output:
                    _authorized(store, context, cached.output)
                    # A reused snapshot retains its lineage, not a new query observation.
                    values.update(cached.model_dump(), status="cached", output=cached.output, query_result=None)
                else:
                    values.update(evaluate(step, flow.params, refs, context))
                if values.get("output") and step.kind in {"source", "sql", "check"}:
                    try:
                        values["grain_checks"] = _grain_checks(
                            store, context, step, values["output"], parents, cached)
                    except (DlcOperationError, KeyError, ValueError, SqlglotError, duckdb.Error):
                        values["grain_checks"] = []
                        values.setdefault("warnings", []).append("未能核对目录中的粒度，请按当前快照手动检查。")
                    upstream = [item for parent in parents for item in parent.grouping]
                    values["grouping"] = list(dict.fromkeys([*upstream, *values["grouping"]]))
                if values.get("output"):
                    inherited = [item for parent in parents for item in parent.time_grain]
                    values["time_grain"] = list(dict.fromkeys([*inherited, *values.get("time_grain", [])]))
            except DlcOperationError as exc:
                values.update(status="failed", error=exc.code)
                if exc.code in {"FLOW_PYTHON_ERROR", "FLOW_REVIEW_REQUIRED", "FLOW_ENVIRONMENT", "COMPUTE_SQL_REJECTED"}:
                    values["warnings"] = [exc.message]
                if exc.code == "FLOW_CANCELLED":
                    report.cancelled = True
            except WorkbookQueryError as exc:
                values.update(status="failed", error="FLOW_DUCKDB_SCOPE", warnings=[str(exc)[:480]])
            except (ValueError, KeyError, ToolInputError, OSError, TimeoutError, RecursionError,
                    SqlglotError, duckdb.Error):
                values.update(status="failed", error="FLOW_CHECK_SCHEMA_AND_CODE")
            # Never turn a partial source window into a whole-population pass.
            if any(parent.limited for parent in parents) or values.get("limited"):
                values["limited"] = True
                warning = f"上游包含旧的 {MAX_ROWS} 行预览窗口。请从源库重新捕获，不能据此确认总体。"
                if warning not in values.get("warnings", []):
                    values.setdefault("warnings", []).append(warning)
                if step.kind == "check" and values["status"] in ("success", "cached"):
                    values.update(status="review", error="FLOW_WINDOW")
            values["ms"] = round((monotonic() - start) * 1000)
            results[step.id] = Result(**values)
            report.running = None
            report.cancelled = report.cancelled or context.is_cancelled()
            report.results.append(results[step.id])
            if (comparison and step.kind == "check" and not report.cancelled
                    and comparison.previous_errors.get(step.id) == "FLOW_VIOLATIONS"
                    and step.id not in comparison.changed_nodes
                    and values["status"] == "success" and values.get("rows") == 0):
                comparison.unchanged_checks_now_empty.append(step.id)
            save(flow.flow, report, context)
        return report

    read = ("filesystem_read",)
    return (operation("flows.activity", Activity, History, activity, read),
            operation("flows.import", ImportFile, DatasetRef, lambda req, ctx: prepare_file(store, req, ctx),
                      (*read, "filesystem_write")),
            operation("flows.links", LinkRequest, Links, lambda req, ctx: suggest(store, req, ctx), read),
            operation("flows.run", RunFlow, Report, run, (*read, "filesystem_write")),
            operation("flows.history", FlowKey, History, history, read),
            operation("flows.preview", Preview, Sample, sample, read, max_output_bytes=5 * 1024 * 1024))
