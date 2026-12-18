"""Restrictions specific to an immutable, single-table workbook query source."""
from __future__ import annotations

from pathlib import Path
from threading import Timer

import duckdb
from sqlglot import exp

from .contracts import FileDatasetHandle
from .sql.readonly_query import parse_single_readonly_query
from .sql.result_limits import QUERY_TIMEOUT_MS
from .store import DataStateStore

_FUNCTIONS = frozenset({
    "SUM", "COUNT", "MAX", "MIN", "AVG", "COALESCE", "NULLIF", "CAST", "ROUND", "ABS",
    "UPPER", "LOWER", "TRIM", "DATE_TRUNC", "TIMESTAMP_TRUNC", "STRFTIME", "EXTRACT",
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


def open_workbook_query(handle: FileDatasetHandle):
    DataStateStore.check_file_dataset(handle)
    return duckdb.connect(str(handle.path), read_only=True, config={
        **MANAGED_DUCKDB_CONFIG, "enable_external_access": False, "lock_configuration": True,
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
