"""Read a projected page from an already authorized workspace file."""
from __future__ import annotations

from datetime import date, time
from decimal import Decimal
import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .service import WorkspaceService

Cell = str | int | float | bool | None


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Predicate(Input):
    field: str
    operator: Literal["equals", "not_equals", "gt", "gte", "lt", "lte", "contains", "starts_with", "ends_with"]
    value: Cell


class Order(Input):
    field: str
    direction: Literal["asc", "desc"]


class Measure(Input):
    field: str
    op: Literal["sum", "avg", "count", "min", "max"]


class PageRequest(Input):
    binding_generation: str = Field(min_length=1)
    path: str = Field(max_length=512)
    version: str | None = None
    fields: list[str] = Field(min_length=1, max_length=12)
    filters: list[Predicate] = Field(default_factory=list, max_length=16)
    sort: list[Order] = Field(default_factory=list, max_length=16)
    measures: dict[str, Measure] = Field(default_factory=dict, max_length=12)
    page: int = Field(ge=1, le=2**53 - 1)
    page_size: int = Field(ge=1, le=100)


class PageResult(BaseModel):
    rows: list[dict[str, Cell]]
    total: int
    version: str


def _cell(value) -> Cell:
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, Decimal) or (isinstance(value, int) and abs(value) >= 2**53):
        return str(value)
    if value is None or isinstance(value, (str, int)) or (isinstance(value, float) and math.isfinite(value)):
        return value
    raise ValueError("Unsupported cell")


def _batches(source, request: PageRequest):
    import pyarrow as pa

    if request.path.endswith(".parquet"):
        import pyarrow.parquet as pq
        parquet = pq.ParquetFile(source)
        schema = parquet.schema_arrow
        needed = {*request.fields, *(m.field for m in request.measures.values()), *(f.field for f in request.filters)}
        if len(set(schema.names)) != len(schema.names) or not needed.issubset(schema.names):
            raise ValueError("Missing or ambiguous column")
        # Preserve physical order even when the view reorders columns.
        fields = [f for f in schema if f.name in needed]
        stream = parquet.iter_batches(columns=[f.name for f in fields])
        return pa.RecordBatchReader.from_batches(pa.schema(fields), stream)
    if source.read(6) == b"ARROW1":
        source.seek(0)
        reader = pa.ipc.open_file(source)
        return pa.RecordBatchReader.from_batches(reader.schema, (reader.get_batch(i) for i in range(reader.num_record_batches)))
    source.seek(0)
    return pa.ipc.open_stream(source)


def _statement(request: PageRequest, names: list[str]):
    # Only the host builds this query. No SQL, paths or expressions from the document.
    def quote(name: str) -> str:
        if not name or "\0" in name:
            raise ValueError("Invalid column")
        return '"' + name.replace('"', '""') + '"'

    def column(name: str) -> str:
        if name not in names:
            raise ValueError("Unknown column")
        return quote(name)

    output = [*request.fields, *request.measures]
    for group in (output, names):
        if len(set(n.casefold() for n in group)) != len(group):
            raise ValueError("Ambiguous columns")
    projection = [column(k) for k in request.fields]
    for alias, measure in request.measures.items():
        projection.append(f"{measure.op}({column(measure.field)}) AS {quote(alias)}")
    sql = "SELECT " + ", ".join(projection) + ", count(*) OVER () FROM incoming"
    operators = {"equals": "IS NOT DISTINCT FROM", "not_equals": "IS DISTINCT FROM",
                 "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}
    predicates, args = [], []
    for f in request.filters:
        key = column(f.field)
        if f.operator in operators:
            predicates.append(f"{key} {operators[f.operator]} ?")
        else:
            predicates.append(f"{f.operator}(CAST({key} AS VARCHAR), ?)")
        args.append(f.value)
    if predicates:
        sql += " WHERE " + " AND ".join(predicates)
    groups = [str(i + 1) for i in range(len(request.fields))]
    if request.measures:
        sql += " GROUP BY " + ", ".join(groups)
    order = [f"{output.index(s.field) + 1} {s.direction}" for s in request.sort]
    if order or request.measures:
        sql += " ORDER BY " + ", ".join(order + groups)
    args.extend((request.page_size, (request.page - 1) * request.page_size))
    return sql + " LIMIT ? OFFSET ?", args, output


def read_page(workspace: WorkspaceService, request: PageRequest) -> PageResult:
    import duckdb

    with workspace.analytical_file(request.path) as (source, version):
        if request.version and request.version != version:
            raise ValueError("Version changed")
        with _batches(source, request) as batches, duckdb.connect(config={
            "enable_external_access": "false", "autoload_known_extensions": "false", "threads": "1",
        }) as db:
            sql, args, output = _statement(request, batches.schema.names)
            db.register("incoming", batches)
            records = db.execute(sql, args).fetchall()
            if not records and request.page > 1:
                raise ValueError("Page no longer available")
            result = PageResult(version=version, total=records[0][-1] if records else 0,
                                rows=[dict(zip(output, map(_cell, row[:-1]), strict=True)) for row in records])
            if len(result.model_dump_json().encode()) > 1024 * 1024:
                raise ValueError("Page too large")
            return result
