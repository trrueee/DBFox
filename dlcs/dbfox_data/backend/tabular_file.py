"""Bounded preparation of flat CSV, JSON, and Parquet attachments."""
from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
import csv
from datetime import UTC, datetime
from hashlib import file_digest, sha256
from pathlib import Path
from threading import Event, Thread
from time import monotonic
from uuid import uuid4

import duckdb
from dbfox_dlc_api import AttachmentResourceHandle, ToolInputError, ToolOutputModel

from .contracts import DataSourceCapability, FileDatasetHandle, TabularFileFormat, TabularFileSource, WorkbookColumn
from .dataset_limits import (
    MAX_DATASET_BYTES as _MAX_DATASET_BYTES,
    MAX_DATASET_CELLS as _MAX_CELLS,
    MAX_DATASET_COLUMNS as _MAX_COLUMNS,
    MAX_DATASET_ROWS as _MAX_ROWS,
)
from .sensitivity import is_sensitive_name
from .sql.row_serializer import serialize_rows
from .store import DataStateStore

_FORMATS: dict[str, TabularFileFormat] = {
    ".csv": "csv", ".json": "json", ".jsonl": "json", ".parquet": "parquet",
}
_MAX_FILE_BYTES = 10 * 1024 * 1024
_PREVIEW_ROWS = 12
_PREVIEW_COLUMNS = 16
_RECORD_BYTES = 256 * 1024
_TIMEOUT_SECONDS = 15
_CAPABILITIES: tuple[DataSourceCapability, ...] = ("tabular_readable", "materializable")


class TabularFileInspection(ToolOutputModel):
    source: TabularFileSource
    columns: tuple[WorkbookColumn, ...]
    column_count: int
    sample_rows: list[dict[str, str | None]]
    truncated: bool
    capabilities: tuple[DataSourceCapability, ...] = _CAPABILITIES


def _verify_source(source: AttachmentResourceHandle) -> None:
    path = source.path
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size != source.byte_count:
            raise ToolInputError("附件已更改或不可用。")
        if not 0 < source.byte_count <= _MAX_FILE_BYTES:
            raise ToolInputError("表格文件必须非空且不超过 10 MiB。")
        with path.open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != source.content_sha256:
                raise ToolInputError("附件已更改或不可用。")
    except OSError:
        raise ToolInputError("附件已更改或不可用。") from None


def _valid_names(names: list[str]) -> bool:
    return (
        0 < len(names) <= _MAX_COLUMNS
        and len({name.casefold() for name in names}) == len(names)
        and all(
            0 < len(name) <= 64 and name == name.strip() and not name.startswith("__")
            and not any(ord(char) < 32 or ord(char) == 127 for char in name)
            for name in names
        )
    )


def _csv_header(path: Path) -> list[str]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        first_line = stream.readline(_RECORD_BYTES + 1)
    if len(first_line) > _RECORD_BYTES:
        raise ToolInputError("CSV 表头超过大小限制。")
    header = next(csv.reader([first_line], strict=True), [])
    if not _valid_names(header):
        raise ToolInputError("CSV 首行须是唯一、非空的字段名，最多 128 列。")
    return header


@contextmanager
def _source_reader(
    source: AttachmentResourceHandle,
    cancelled: Callable[[], bool],
    destination: str = ":memory:",
) -> Iterator[duckdb.DuckDBPyConnection]:
    if cancelled():
        raise ToolInputError("表格文件读取已取消。")
    _verify_source(source)
    deadline = monotonic() + _TIMEOUT_SECONDS
    with duckdb.connect(destination, config={
        "autoinstall_known_extensions": False, "autoload_known_extensions": False,
        "allow_unsigned_extensions": False, "threads": 1, "memory_limit": "128MB",
        "temp_directory": "",
    }) as connection:
        connection.execute("SET allowed_paths = ?", [[str(source.path)]])
        connection.execute("SET enable_external_access = false")
        connection.execute("SET lock_configuration = true")
        finished = Event()
        interrupted = Event()

        def watch() -> None:
            while not finished.wait(0.05):
                if cancelled() or monotonic() >= deadline:
                    interrupted.set()
                    connection.interrupt()
                    return

        watcher = Thread(target=watch, daemon=True)
        watcher.start()
        try:
            yield connection
            if interrupted.is_set() or cancelled() or monotonic() >= deadline:
                raise ToolInputError("表格文件读取已取消或超时。")
            _verify_source(source)
        except duckdb.InterruptException:
            raise ToolInputError("表格文件读取已取消或超时。") from None
        except (duckdb.Error, csv.Error, UnicodeError, OSError):
            # Native errors can include file locations and excerpts from the attachment.
            raise ToolInputError("无法读取表格文件。请检查文件格式、编码、数据类型和大小。") from None
        finally:
            finished.set()
            watcher.join()


def _read_file(
    connection: duckdb.DuckDBPyConnection, path: Path, suffix: str, format: TabularFileFormat,
) -> tuple[duckdb.DuckDBPyRelation, tuple[WorkbookColumn, ...]]:
    if format == "csv":
        header = _csv_header(path)
        relation = connection.read_csv(
            str(path), delimiter=",", header=True, quotechar='"', escapechar='"',
            all_varchar=True, strict_mode=True, ignore_errors=False,
            allow_quoted_nulls=False, compression="none", max_line_size=_RECORD_BYTES, sample_size=512,
        )
        if relation.columns != header:
            raise ToolInputError("CSV 表头与读取到的字段不一致。")
    elif format == "json":
        relation = connection.read_json(
            str(path), format="newline_delimited" if suffix == ".jsonl" else "auto",
            records="true", convert_strings_to_integers=False, sample_size=512,
            maximum_depth=8, maximum_object_size=_RECORD_BYTES,
            ignore_errors=False, compression="uncompressed",
        )
    else:
        relation = connection.read_parquet(str(path), hive_partitioning=False)
    if not _valid_names(relation.columns):
        raise ToolInputError("表格须包含 1 至 128 个唯一且非空的字段。")
    if any(data_type.id in {"list", "array", "map", "struct", "union"} for data_type in relation.types):
        raise ToolInputError("仅支持平铺字段。请先将嵌套数组或对象展开为表格。")
    columns = tuple(
        WorkbookColumn(name=name, type=str(data_type), source_column=index)
        for index, (name, data_type) in enumerate(zip(relation.columns, relation.types, strict=True), 1)
    )
    return relation, columns


class TabularFileService:
    def __init__(self, store: DataStateStore):
        self.store = store

    def inspect(
        self, source: AttachmentResourceHandle, cancelled: Callable[[], bool] = lambda: False,
    ) -> TabularFileInspection:
        suffix, reference = self._source(source)
        with _source_reader(source, cancelled) as connection:
            relation, columns = _read_file(connection, source.path, suffix, reference.format)
            raw = relation.limit(_PREVIEW_ROWS + 1).fetchall()
            if not raw:
                raise ToolInputError("文件没有可分析的记录。")
            names = relation.columns
            sensitive = {name for name in names if is_sensitive_name(name)}
            sample = serialize_rows(
                [
                    {name: "[已隐藏]" if name in sensitive and value is not None else value
                     for name, value in zip(names, row, strict=True)}
                    for row in raw[:_PREVIEW_ROWS]
                ],
                names, max_columns=_PREVIEW_COLUMNS, max_cell_chars=96, max_response_bytes=16_384,
            )
            return TabularFileInspection(
                source=reference, columns=columns[:_PREVIEW_COLUMNS], column_count=len(columns),
                sample_rows=sample.rows, truncated=len(raw) > _PREVIEW_ROWS or sample.truncated,
            )

    def prepare(
        self, source: AttachmentResourceHandle, cancelled: Callable[[], bool] = lambda: False,
    ) -> FileDatasetHandle:
        suffix, reference = self._source(source)
        recipe = sha256(f"tabular-v1:{source.session_id}:{source.id}:{source.content_sha256}:{suffix}".encode()).hexdigest()
        dataset_id = "tab_" + recipe[:32]
        existing = self.store.get_file_dataset(dataset_id)
        if existing is not None:
            try:
                self.store.check_file_dataset(existing)
            except ValueError:
                pass
            else:
                if cancelled():
                    raise ToolInputError("表格文件读取已取消。")
                return existing
        root = self.store.file_dataset_root
        root.mkdir(parents=True, exist_ok=True)
        temporary = root / f"{dataset_id}.{uuid4().hex}.tmp"
        try:
            with _source_reader(source, cancelled, str(temporary)) as connection:
                relation, columns = _read_file(connection, source.path, suffix, reference.format)
                limit = min(_MAX_ROWS, _MAX_CELLS // len(columns))
                relation.create_view("attachment_input")
                connection.execute(
                    "CREATE TABLE data AS SELECT *, row_number() OVER () AS __source_row "
                    "FROM attachment_input LIMIT ?", [limit + 1],
                )
                row_count = connection.execute("SELECT COUNT(*) FROM data").fetchone()
                if row_count is None or not row_count[0]:
                    raise ToolInputError("文件没有可分析的记录。")
                if row_count[0] > limit:
                    raise ToolInputError("文件超过 10 万行或 100 万个单元格，请拆分后重试。")
                connection.execute("DROP VIEW attachment_input")
                connection.execute("CHECKPOINT")
            if temporary.stat().st_size > _MAX_DATASET_BYTES:
                raise ToolInputError("文件解码后的数据集超过 64 MiB，请拆分后重试。")
            with temporary.open("rb") as stream:
                digest = file_digest(stream, "sha256").hexdigest()
            if cancelled():
                raise ToolInputError("表格文件读取已取消。")
            handle = FileDatasetHandle(
                id=dataset_id, scope_version=recipe, project_id=source.project_id, session_id=source.session_id,
                display_name=source.display_name, path=root / f"{dataset_id}.duckdb", source_path=source.path,
                file_sha256=digest, source=reference, columns=columns, row_count=row_count[0],
                created_at=datetime.now(UTC).isoformat(),
            )
            return self.store.publish_file_dataset(handle, temporary)
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _source(source: AttachmentResourceHandle) -> tuple[str, TabularFileSource]:
        suffix = Path(source.display_name).suffix.casefold()
        format = _FORMATS.get(suffix)
        if format is None:
            raise ToolInputError("此工具支持 CSV、JSON、JSONL 和 Parquet；Excel 请使用工作簿工具。")
        return suffix, TabularFileSource(
            attachment_id=source.id, content_sha256=source.content_sha256, format=format,
        )
