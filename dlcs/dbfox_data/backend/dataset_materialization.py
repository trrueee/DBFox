"""Publish the native rows of an admitted SQL result as a private DuckDB dataset."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from concurrent.futures import CancelledError
from contextlib import contextmanager
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from hashlib import file_digest, sha256
from pathlib import Path
import re
from threading import Event, Thread
from time import monotonic
from typing import Any
from uuid import UUID, uuid4

import duckdb
from dbfox_dlc_api import ToolInputError, json_dumps

from .connection import DataConnectionBoundary
from .contracts import (
    ComputeBundleSource, ComputeResultSource, FileDatasetHandle, ManagedDatasetSource,
    QuerySourceHandle, ResultDatasetSource, WorkbookColumn,
)
from .dataset_limits import MAX_DATASET_BYTES, MAX_DATASET_COLUMNS
from .sql.result_limits import QUERY_TIMEOUT_MS
from .store import DataStateStore
from .workbook_query import MANAGED_DUCKDB_CONFIG


_SCALAR_TYPES = {
    bool: "BOOLEAN", int: "BIGINT", float: "DOUBLE", str: "VARCHAR", bytes: "BLOB",
    date: "DATE", datetime: "TIMESTAMP", time: "TIME", timedelta: "INTERVAL", UUID: "UUID",
}
_DUCKDB_TYPES = frozenset(_SCALAR_TYPES.values()) | {
    "TINYINT", "SMALLINT", "INTEGER", "HUGEINT", "UTINYINT", "USMALLINT", "UINTEGER", "UBIGINT",
    "FLOAT", "TIMESTAMP WITH TIME ZONE", "TIME WITH TIME ZONE",
}
_DECIMAL_TYPE = re.compile(r"DECIMAL\((\d+),(\d+)\)")


def _native_type(value: Any) -> str:
    if isinstance(value, Decimal):
        if value.is_finite():
            parts = value.as_tuple()
            exponent = int(parts.exponent)
            scale = max(0, -exponent)
            width = max(1, scale, len(parts.digits) + max(0, exponent))
            if width <= 38:
                return f"DECIMAL({width},{scale})"
        raise ToolInputError("A decimal cannot be stored exactly within DuckDB's 38-digit limit.")
    if isinstance(value, int) and not isinstance(value, bool) and not -(2**63) <= value < 2**63:
        if 0 <= value < 2**64:
            return "UBIGINT"
        raise ToolInputError("The query returned an integer outside the supported storage range.")
    if isinstance(value, (datetime, time)) and value.utcoffset() is not None:
        return ("TIMESTAMP" if isinstance(value, datetime) else "TIME") + " WITH TIME ZONE"
    if type(value) in _SCALAR_TYPES:
        return _SCALAR_TYPES[type(value)]
    raise ToolInputError("The query returned a column type that cannot be materialized without conversion.")


def _merge_type(current: str | None, column_type: str) -> str:
    if current is None or current == column_type:
        return column_type
    first = _DECIMAL_TYPE.fullmatch(current)
    second = _DECIMAL_TYPE.fullmatch(column_type)
    if first and second:
        scale = max(int(first[2]), int(second[2]))
        width = max(int(first[1]) - int(first[2]), int(second[1]) - int(second[2])) + scale
        if width <= 38:
            return f"DECIMAL({width},{scale})"
    if {current, column_type} == {"BIGINT", "UBIGINT"}:
        return "HUGEINT"
    raise ToolInputError("The query returned mixed or overflowing types. Cast the column explicitly before materializing it.")


def capture_schema(description, dialect, *, native_copy=False):
    names = [str(column[0]) for column in description]
    if (not 0 < len(names) <= MAX_DATASET_COLUMNS or len({name.casefold() for name in names}) != len(names)
            or any(not name or len(name) > 256 or "\x00" in name for name in names)):
        raise ToolInputError("Materialization requires 1–128 distinct, named output columns.")
    native = [str(column[1]).upper() if dialect == "duckdb" else None for column in description]
    # Python datetime cannot carry nanoseconds. Only permit these types on
    # paths that keep the entire column inside DuckDB.
    allowed = _DUCKDB_TYPES | {"TIMESTAMP_NS", "TIMESTAMP_MS", "TIMESTAMP_S"} if native_copy else _DUCKDB_TYPES
    if any(value is not None and value not in allowed and not _DECIMAL_TYPE.fullmatch(value)
           for value in native):
        raise ToolInputError("The query contains an unsupported DuckDB type. Cast it explicitly before materializing it.")
    return names, native


def measure_payload(db, table, columns):
    """Measure variable bytes before copying an owner-bound DuckDB relation."""
    sizes = ["COUNT(*)"]
    for col in columns:
        name = '"' + col.name.replace('"', '""') + '"'
        if col.type == "VARCHAR":
            sizes.append(f"SUM(strlen({name}))")
        elif col.type == "BLOB":
            sizes.append(f"SUM(octet_length({name}))")
    count, *payloads = db.execute(f"SELECT {', '.join(sizes)} FROM {table}").fetchone()
    return count, sum(size or 0 for size in payloads)


def _capture(cursor, dialect, checkpoint, database):
    """Consume one admitted cursor, widening only losslessly. Never publish a prefix."""
    import pyarrow as pa

    first = cursor.fetchmany(1) if cursor.description is None else []
    names, native = capture_schema(cursor.description or (), dialect)
    fields = ['"' + name.replace('"', '""') + '"' for name in names]
    inferred = list(native)
    types = [t or "VARCHAR" for t in native]
    database.execute("CREATE TABLE main.data (" + ", ".join(
        f"{field} {kind}" for field, kind in zip(fields, types, strict=True)) + ")")
    count = 0
    # Independent of the display and model budgets. Charge variable data and
    # validity slots as well as the on-disk size checked by publish_dataset.
    size = 0
    batch_size = min(4096, 32768 // len(names))
    batch = first or cursor.fetchmany(batch_size)
    while batch:
        checkpoint()
        rows = []
        for source_row in batch:
            row = tuple(bytes(v) if isinstance(v, memoryview) else v for v in source_row)
            size += 17 * len(names)
            for i, value in enumerate(row):
                if value is not None:
                    if isinstance(value, (str, bytes)):
                        size += len(value.encode() if isinstance(value, str) else value)
                    if not native[i]:
                        inferred[i] = _merge_type(inferred[i], _native_type(value))
            if size > MAX_DATASET_BYTES:
                raise ToolInputError("The SELECT exceeds the 64 MiB snapshot budget. Project fewer fields or aggregate at source.")
            rows.append(row)
        for i, kind in enumerate(inferred):
            if kind and kind != types[i]:
                database.execute(f"ALTER TABLE main.data ALTER {fields[i]} TYPE {kind}")
                types[i] = kind
        # Pin the monetary scale even across batches of all-null or small values.
        if all(_DECIMAL_TYPE.fullmatch(t) or t in {
                "VARCHAR", "BIGINT", "INTEGER", "DOUBLE", "FLOAT", "BOOLEAN", "BLOB", "DATE", "TIMESTAMP"}
               for t in types):
            arrays = []
            for kind, values in zip(types, zip(*rows, strict=True), strict=True):
                decimal = _DECIMAL_TYPE.fullmatch(kind)
                dtype = pa.decimal128(int(decimal[1]), int(decimal[2])) if decimal else None
                arrays.append(pa.array(values, type=dtype))
            block = pa.Table.from_arrays(arrays, names=names)
            database.register("capture_batch", block)
            try:
                database.execute("INSERT INTO main.data SELECT * FROM capture_batch")
            finally:
                database.unregister("capture_batch")
        else:
            database.executemany("INSERT INTO main.data VALUES (" + ", ".join("?" for _ in names) + ")", rows)
        count += len(rows)
        batch = cursor.fetchmany(batch_size)
    return tuple(WorkbookColumn(name=n, type=t, source_column=None)
                 for n, t in zip(names, types, strict=True)), count


@contextmanager
def snapshot_writer(path: Path, checkpoint: Callable[[], None], *, inputs=(), owned_parquet: Path | None = None):
    """Only owner-created files may be attached. Never run query text on this connection."""
    paths = []
    if owned_parquet is not None:
        if owned_parquet.parent != path.parent or owned_parquet.is_symlink() or owned_parquet.suffix != ".parquet":
            raise ValueError("Expected a staged private Parquet file")
        paths.append(owned_parquet.resolve(strict=True).as_posix())
    if owned_parquet is not None and inputs:
        raise ValueError("Cannot combine staged Parquet and attached databases")
    for handle in inputs:
        checkpoint()
        DataStateStore.check_file_dataset(handle)
        parent = handle.path.resolve(strict=True)
        # DuckDB probes the WAL even for a read-only attach. A live journal
        # would make the file digest insufficient to identify the input.
        wal = parent.with_suffix(parent.suffix + ".wal")
        if wal.exists() or wal.is_symlink():
            raise ToolInputError("A prepared dataset has an unexpected journal.")
        paths.extend([parent.as_posix(), wal.as_posix()])
    with duckdb.connect(str(path), config=MANAGED_DUCKDB_CONFIG) as database:
        if paths:
            database.execute("SET allowed_paths = ?", [paths])
        database.execute("SET enable_external_access = false")
        database.execute("SET lock_configuration = true")
        finished = Event()

        def interrupt_when_stopped() -> None:
            while not finished.wait(0.05):
                try:
                    checkpoint()
                except (CancelledError, TimeoutError):
                    database.interrupt()
                    return

        watcher = Thread(target=interrupt_when_stopped, daemon=True)
        watcher.start()
        try:
            for i, filename in enumerate(paths[::2] if owned_parquet is None else ()):
                checkpoint()
                quoted = filename.replace("'", "''")
                database.execute(f"ATTACH '{quoted}' AS src{i} (READ_ONLY, TYPE DUCKDB)")
            database.execute("BEGIN TRANSACTION")
            yield database
            checkpoint()
            database.execute("COMMIT")
            database.execute("CHECKPOINT")
        except duckdb.Error as exc:
            checkpoint()
            raise ToolInputError("DuckDB could not store the captured values within the dataset limits.") from exc
        finally:
            finished.set()
            watcher.join()


def _write_snapshot(path: Path, columns: tuple[WorkbookColumn, ...], rows: list[tuple], checkpoint: Callable[[], None]) -> None:
    with snapshot_writer(path, checkpoint) as database:
        names = ['"' + column.name.replace('"', '""') + '"' for column in columns]
        fields = [f"{name} {column.type}" for name, column in zip(names, columns, strict=True)]
        database.execute(f"CREATE TABLE main.data ({', '.join(fields)})")
        insert = f"INSERT INTO main.data VALUES ({', '.join('?' for _ in columns)})"
        for index in range(0, len(rows), 256):
            checkpoint()
            database.executemany(insert, rows[index:index + 256])


def materialize_result(
    store: DataStateStore,
    connection: DataConnectionBoundary,
    handle: QuerySourceHandle,
    source: ResultDatasetSource,
    *,
    sql: str,
    parameters: Mapping[str, Any],
    session_id: str,
    invocation_id: str,
    cancelled: Callable[[], bool],
) -> FileDatasetHandle:
    project_id = handle.project_id if isinstance(handle, FileDatasetHandle) else handle.profile.project_id
    if (isinstance(handle, FileDatasetHandle) and isinstance(handle.source, ComputeBundleSource)
            and not parameters and sha256(sql.encode()).hexdigest() == handle.source.executed_sha256):
        source = ComputeResultSource(**source.model_dump(), computation=handle.source)
    identity = sha256(json_dumps([session_id, invocation_id, source.result_artifact_id, source.query_fingerprint]).encode()).hexdigest()

    def stage(path, checkpoint):
        with snapshot_writer(path, checkpoint) as database:
            return connection.execute_readonly(
                handle, sql, invocation_id=invocation_id, cancellation_probe=cancelled, parameters=parameters,
                consume_cursor=lambda cursor: _capture(cursor, handle.dialect, checkpoint, database),
            )

    return publish_dataset(
        store, source, identity=identity, project_id=project_id, session_id=session_id,
        stage=stage, cancelled=cancelled, label="结果快照",
    )


def publish_capture(
    store: DataStateStore,
    source: ManagedDatasetSource,
    *,
    identity: str,
    project_id: str,
    session_id: str,
    capture: Callable[[Callable[[], None]], tuple[tuple[WorkbookColumn, ...], list[tuple]]],
    cancelled: Callable[[], bool],
    label: str,
    compute_program: str | None = None,
) -> FileDatasetHandle:
    def stage(path, checkpoint):
        columns, rows = capture(checkpoint)
        _write_snapshot(path, columns, rows, checkpoint)
        return columns, len(rows)

    return publish_dataset(store, source, identity=identity, project_id=project_id, session_id=session_id,
                           stage=stage, cancelled=cancelled, label=label, compute_program=compute_program)


def publish_dataset(
    store: DataStateStore, source: ManagedDatasetSource, *, identity: str, project_id: str, session_id: str,
    stage: Callable[[Path, Callable[[], None]], tuple[tuple[WorkbookColumn, ...], int]],
    cancelled: Callable[[], bool], label: str, compute_program: str | None = None,
) -> FileDatasetHandle:
    """Single private publication boundary for SQL captures and derived data objects."""
    dataset_id = "dataset_" + identity[:32]
    deadline = monotonic() + QUERY_TIMEOUT_MS / 1_000

    def checkpoint() -> None:
        if cancelled():
            raise CancelledError("Dataset materialization was cancelled.")
        if monotonic() >= deadline:
            raise TimeoutError("Dataset materialization exceeded its time limit.")

    checkpoint()
    existing = store.get_file_dataset(dataset_id)
    if existing is not None:
        if (existing.source != source or existing.compute_program != compute_program
                or existing.session_id != session_id or existing.project_id != project_id
                or existing.scope_version != identity):
            raise ToolInputError("The existing dataset has inconsistent provenance.")
        store.resolve_artifact_database(existing.id, existing.scope_version)
        checkpoint()
        return existing

    root = store.file_dataset_root
    root.mkdir(parents=True, exist_ok=True)
    temporary = root / f"{dataset_id}.{uuid4().hex}.tmp"
    try:
        columns, row_count = stage(temporary, checkpoint)
        observed_at = datetime.now(UTC).isoformat()
        byte_count = temporary.stat().st_size
        if byte_count > MAX_DATASET_BYTES:
            raise ToolInputError("The resulting DuckDB file exceeds 64 MiB.")
        with temporary.open("rb") as stream:
            digest = file_digest(stream, "sha256").hexdigest()
        if isinstance(source, ResultDatasetSource):
            store.resolve(source.resource)
        # Derived datasets revalidate the full chain, including parent digest,
        # in the publisher below.
        checkpoint()
        return store.publish_file_dataset(FileDatasetHandle(
            id=dataset_id, scope_version=identity, project_id=project_id, session_id=session_id,
            display_name=f"{label} {dataset_id[-8:]}", path=root / f"{dataset_id}.duckdb",
            file_sha256=digest, byte_count=byte_count, source=source, compute_program=compute_program,
            columns=columns, row_count=row_count, created_at=observed_at,
        ), temporary)
    finally:
        temporary.unlink(missing_ok=True)
        temporary.with_suffix(".tmp.wal").unlink(missing_ok=True)
