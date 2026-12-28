"""Restrictions specific to an immutable, single-table workbook query source."""
from __future__ import annotations

import json
from pathlib import Path
from threading import Timer

import duckdb
from sqlglot import exp

from .contracts import ComputeBundleSource, FileDatasetHandle
from .sql.readonly_query import parse_single_readonly_query
from .sql.result_limits import QUERY_TIMEOUT_MS
from .store import DataStateStore

_FUNCTIONS = frozenset({
    "SUM", "COUNT", "MAX", "MIN", "AVG", "COALESCE", "NULLIF", "CAST", "ROUND", "ABS",
    "UPPER", "LOWER", "TRIM", "DATE_TRUNC", "TIMESTAMP_TRUNC", "STRFTIME", "EXTRACT",
    # SQLGlot canonical names for built-in temporal, statistical and window operations.
    "TIME_TO_STR", "DATE_PART", "DATEDIFF", "SUBSTRING",
    "PERCENTILE_CONT", "PERCENTILE_DISC", "MEDIAN", "STDDEV_SAMP", "STDDEV_POP",
    "VARIANCE", "VARIANCE_POP", "CORR", "SQRT", "LAG", "LEAD", "PERCENT_RANK", "NTILE",
    "YEAR", "MONTH", "DAY", "ROW_NUMBER", "RANK", "DENSE_RANK", "IF", "CASE",
    "AND", "OR", "NOT",
    "REGEXP_EXTRACT", "REGEXP_REPLACE", "LIKE", "ILIKE",
})

MANAGED_DUCKDB_CONFIG = {
    "autoinstall_known_extensions": False, "autoload_known_extensions": False,
    "allow_unsigned_extensions": False, "threads": 1, "memory_limit": "128MB",
    "max_temp_directory_size": "0B",
}


class WorkbookQueryError(ValueError):
    """A bounded, public-safe explanation of the workbook SQL subset."""


def validate_workbook_query(sql: str) -> None:
    expression = parse_single_readonly_query(sql, "duckdb")
    ctes = {cte.alias for cte in expression.find_all(exp.CTE)}
    tables = list(expression.find_all(exp.Table))
    if not any(t.name == "data" and isinstance(t.this, exp.Identifier) for t in tables):
        raise WorkbookQueryError("Workbook queries must read the prepared data table")
    for table in tables:
        if not isinstance(table.this, exp.Identifier) or table.catalog or table.db not in ("", "main") or table.name not in {"data", *ctes}:
            raise WorkbookQueryError("Only the prepared workbook table and local CTEs are allowed")
    for node in expression.walk():
        if isinstance(node, exp.TryCast):
            raise WorkbookQueryError("Tolerant conversion cannot bypass workbook type checks")
        if isinstance(node, exp.Func):
            name = node.name if isinstance(node, exp.Anonymous) else node.sql_name()
            if str(name).upper() not in _FUNCTIONS:
                raise WorkbookQueryError("This function is outside the supported workbook analysis scope. "
                                         "Supported functions: " + ", ".join(sorted(_FUNCTIONS)))


def binding_diagnostic(handle: FileDatasetHandle, sql: str, error: duckdb.BinderException) -> str:
    """Map DuckDB's structured error back to the author's SELECT, never the storage CTEs."""
    generic = "Workbook query is unsupported or references unavailable data."
    try:
        # The Python driver prefixes the JSON with the exception category.
        raw = str(error)
        detail = json.loads(raw[raw.index("{"):])
        if not isinstance(detail, dict) or detail.get("error_subtype") != "COLUMN_NOT_FOUND":
            return generic
        bundle = isinstance(handle.source, ComputeBundleSource)
        program = handle.compute_program if bundle else sql
        if not program:
            return generic
        query = parse_single_readonly_query(program, "duckdb")
        positions = sorted({(c.this.meta["line"], c.this.meta["col"]) for c in query.find_all(exp.Column)
                            if c.name == detail.get("name") and "line" in c.this.meta and "col" in c.this.meta})
        if not positions:
            return generic
        # Do not publish driver text, SQL fragments, raw identifiers or literal values.
        points = "、".join(f"{line}:{col}" for line, col in positions[:8])
        hint = "请按各输入别名使用原始列名，修改后重新绑定。" if bundle else "请核对数据集列名。"
        return f"找不到列。请检查 SQL 中同名引用的结束位置（行:列）{points}。{hint}"
    except (ValueError, RecursionError):
        return generic


def open_workbook_query(handle: FileDatasetHandle):
    DataStateStore.check_file_dataset(handle)
    return duckdb.connect(str(handle.path), read_only=True, config={
        **MANAGED_DUCKDB_CONFIG, "enable_external_access": False, "lock_configuration": True,
        # DuckDB requires identical configuration for concurrent preview and EXPLAIN.
        "errors_as_json": True,
    })


def write_dataset_parquet(handle: FileDatasetHandle, output: Path, sql: str) -> None:
    if output.parent != handle.path.parent or output.exists() or output.is_symlink():
        raise ValueError("Parquet export requires a new owner-controlled output file")
    journal = handle.path.with_suffix(handle.path.suffix + ".wal")
    if journal.exists() or journal.is_symlink():
        raise ValueError("Cannot export a dataset with an unexpected journal")
    DataStateStore.check_file_dataset(handle)
    validate_workbook_query(sql)
    with duckdb.connect(config=MANAGED_DUCKDB_CONFIG) as connection:
        database_path = "'" + handle.path.resolve().as_posix().replace("'", "''") + "'"
        output_path = "'" + output.resolve().as_posix().replace("'", "''") + "'"
        # Only the fixed, hash-checked owner file is opened during setup.
        connection.execute(f"ATTACH {database_path} AS dataset (READ_ONLY)")
        connection.execute(f"SET allowed_paths = [{output_path}]")
        connection.execute("SET enable_external_access = false")
        connection.execute("SET lock_configuration = true")
        connection.execute("USE dataset")
        timer = Timer(QUERY_TIMEOUT_MS / 1_000, connection.interrupt)
        timer.start()
        try:
            connection.execute(f"COPY ({sql}) TO {output_path} (FORMAT PARQUET)")
        finally:
            timer.cancel()
            timer.join()
