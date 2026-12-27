"""The Data implementation of Pi read for project tables."""
from __future__ import annotations

from contextlib import closing
import csv
from io import TextIOWrapper
import json
from pathlib import PurePosixPath
from time import monotonic

from dbfox_dlc_api import (
    BaseTool, Field, ToolExecutionSpec, ToolInputError, ToolInputModel, ToolObservationProjection,
    ToolOutputModel, ToolPolicy, ToolPresentation, ToolResourceRequirement,
)
from openpyxl import load_workbook
from pydantic import JsonValue

from .parquet_exchange import WORKSPACE
from .sensitivity import is_sensitive_name
from .workbook import INSPECT_MAX_BYTES, check_archive, checkpoint, inspect_sheets


class ReadInput(ToolInputModel):
    path: str = Field(min_length=1, max_length=512)
    sheet: str | None = Field(default=None, min_length=1, max_length=128)
    offset: int = Field(default=1, ge=1)
    limit: int = Field(default=8, ge=1)


class ReadOutput(ToolOutputModel):
    path: str
    version: str
    structure: dict[str, JsonValue]
    preview: dict[str, JsonValue]


def _fits(data):
    return len(json.dumps(data, ensure_ascii=False).encode()) <= INSPECT_MAX_BYTES


def _delimited(source, request, cancelled, deadline):
    kind = PurePosixPath(request.path).suffix.lower()[1:]
    structure = {"format": kind, "type": "text", "header_inferred": False}
    rows = []
    preview = {"first_row": request.offset, "rows": rows, "more": False}
    with TextIOWrapper(source, encoding="utf-8-sig", newline="") as text:
        reader = csv.reader(text, delimiter="," if kind == "csv" else "\t", strict=True)
        sensitive = set()
        for index, record in enumerate(reader, 1):
            if index == 1:
                structure["first_row_columns"] = len(record)
                sensitive = {i for i, name in enumerate(record[:16]) if is_sensitive_name(name)}
            if index % 1024 == 0:
                checkpoint(cancelled, deadline)
            if index < request.offset:
                continue
            if len(rows) >= min(64, request.limit):
                preview["more"] = True
                break
            rows.append(["[REDACTED]" if index > 1 and i in sensitive
                         else value if len(value) <= 120 else value[:120] + "…"
                         for i, value in enumerate(record[:16])])
            if not _fits([structure, preview]):
                rows.pop()
                preview["more"] = True
                break
    return structure, preview


def _workbook(source, request, cancelled, deadline):
    stats = check_archive(source, cancelled, deadline)
    source.seek(0)
    with closing(load_workbook(source, read_only=True, data_only=False, keep_links=False)) as book:
        sheets = [{"name": ws.title, **stats[ws._worksheet_path]} for ws in book.worksheets
                  if ws.sheet_state == "visible"]
        selected = [s for s in sheets if not request.sheet or s["name"] == request.sheet]
        if not selected:
            raise ToolInputError("请选择可见工作表的完整名称。")
        structure = {"format": "xlsx", "visible_sheets": sheets, "formulas_recalculated": False}
        preview = {"tables": [], "omitted_sheets": []}
        for sheet in selected:
            top = request.offset
            if top > sheet["rows"]:
                preview["omitted_sheets"].append(sheet["name"])
                continue
            end = min(sheet["rows"], top + min(64, request.limit) - 1)
            right = chr(64 + min(16, sheet["columns"]))
            view = inspect_sheets(book, stats, sheet["name"], f"A{top}:{right}{end}", cancelled, deadline)
            table = view["table"]
            # Headers are already in the sample. Do not duplicate their values.
            del table["candidate_headers"]
            preview["tables"].append(table)
            if not _fits([structure, preview]):
                preview["tables"].pop()
                preview["omitted_sheets"].append(sheet["name"])
        return structure, preview


def _columnar(source, request, cancelled, deadline):
    import pyarrow as pa
    import pyarrow.parquet as pq

    if request.path.lower().endswith(".parquet"):
        reader = pq.ParquetFile(source)
        schema, count = reader.schema_arrow, reader.metadata.num_rows
        batches = reader.iter_batches(batch_size=4096, columns=schema.names[:16])
        kind = "parquet"
    else:
        ipc_file = source.read(6) == b"ARROW1"
        source.seek(0)
        reader = pa.ipc.open_file(source) if ipc_file else pa.ipc.open_stream(source)
        schema, count = reader.schema, None
        batches = (reader.get_batch(i) for i in range(reader.num_record_batches)) if ipc_file else iter(reader)
        kind = "arrow_file" if ipc_file else "arrow_stream"
    if len(set(schema.names)) != len(schema.names):
        raise ToolInputError("列名重复，请使用项目程序按列位置检查。")
    structure = dict(format=kind, total_rows=count, column_count=len(schema),
                     columns=[{"name": f.name, "type": str(f.type)} for f in list(schema)[:16]])
    rows = []
    preview = {"first_row": request.offset, "rows": rows, "more": False}
    skip = request.offset - 1
    for batch in batches:
        checkpoint(cancelled, deadline)
        if skip >= batch.num_rows:
            skip -= batch.num_rows
            continue
        for index in range(skip, batch.num_rows):
            if len(rows) >= min(64, request.limit):
                preview["more"] = True
                return structure, preview
            row = []
            for i, name in enumerate(schema.names[:16]):
                value = batch.column(i)[index]
                if not value.is_valid:
                    row.append(None)
                elif is_sensitive_name(name):
                    row.append("[REDACTED]")
                elif pa.types.is_nested(value.type) or pa.types.is_binary(value.type) or pa.types.is_large_binary(value.type):
                    row.append("[complex value]")
                else:
                    text = str(value.as_py())
                    row.append(text if len(text) <= 120 else text[:120] + "…")
            rows.append(row)
            if not _fits([structure, preview]):
                rows.pop()
                preview["more"] = True
                return structure, preview
        skip = 0
    return structure, preview


class ProjectTableReadTool(BaseTool[ReadInput, ReadOutput]):
    name = "project_table_read"
    group = "query"
    description = "Read a bounded sample of a project XLSX, CSV, TSV, Parquet or Arrow file."
    input_model = ReadInput
    output_model = ReadOutput
    policy = ToolPolicy(risk_level="safe")
    presentation = ToolPresentation(title="预览项目表格", category="explore")
    execution = ToolExecutionSpec(
        backend="isolated_process", timeout_seconds=60, recovery="retry_safe", max_output_bytes=32_768,
        capabilities=("filesystem_read",),
        required_resources=(ToolResourceRequirement(kind=WORKSPACE, require_explicit_scope=True),),
    )

    def run(self, tool_input, context):
        workspace = context.require_one(WORKSPACE)
        path = workspace.normalize(tool_input.path)
        suffix = PurePosixPath(path).suffix.lower()
        if tool_input.sheet and suffix != ".xlsx":
            raise ToolInputError("只有工作簿可以指定工作表。")
        inspect = {".xlsx": _workbook, ".csv": _delimited, ".tsv": _delimited}.get(suffix, _columnar)
        try:
            with workspace.analytical_file(path, preview=True) as (source, version):
                structure, preview = inspect(source, tool_input, context.is_cancelled, monotonic() + 60)
            if not _fits([structure, preview]):
                raise ToolInputError("表格结构超出预览大小，请用项目程序检视。")
            return ReadOutput(path=path, version=version, structure=structure, preview=preview)
        except ToolInputError:
            raise
        except (UnicodeDecodeError, csv.Error) as exc:
            raise ToolInputError("请用项目程序检查编码、分隔符和引号。文本表格预览使用 UTF-8。") from exc
        except Exception as exc:
            raise ToolInputError("无法预览，请核对项目授权、文件格式和版本，或使用已授权的项目程序。") from exc

    def project_observation(self, *, status, output, artifacts):
        if status != "success":
            return ToolObservationProjection(summary="项目表格预览未完成。")
        return ToolObservationProjection(
            summary="项目表格样本，最多预览前16列。行值仅本次执行可见，恢复后请重新读取。全量计算请用项目程序。",
            facts={k: output[k] for k in ("path", "version", "structure")},
            provider_payload=output,
        )
