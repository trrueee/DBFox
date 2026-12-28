"""Exchange a complete, typed table with the explicitly authorized Pi workspace."""
from __future__ import annotations

from concurrent.futures import CancelledError
from hashlib import sha256
from typing import Literal
from uuid import uuid4

import duckdb
from dbfox_dlc_api import (
    BaseTool, ExtensionToolRunContext, Field, ToolExecutionSpec, ToolInputError,
    ToolInputModel, ToolObservationProjection, ToolOutputModel, ToolPolicy,
    ToolPresentation, ToolResourceRequirement,
)

from .contracts import (
    ComputeBundleSource, ComputeInputBinding, FileDatasetHandle, ParquetExchangeSource, WorkbookColumn,
)
from .database_selection import select_database
from .dataset_limits import MAX_DATASET_BYTES
from .dataset_materialization import capture_schema, measure_payload, publish_dataset, snapshot_writer
from .resource_kind import DATABASE_RESOURCE_KIND
from .tool_contracts import Identifier
from .workbook_query import write_dataset_parquet

WORKSPACE = "dbfox.workspace.root"


class ExchangeInput(ToolInputModel):
    action: Literal["export", "import"]
    filename: str = Field(min_length=9, max_length=255, pattern=r"^[^/\\:\x00]+\.parquet$")
    database_ids: list[Identifier] = Field(min_length=1, max_length=4)


class ExchangeOutput(ToolOutputModel):
    filename: str
    sha256: str
    byte_count: int
    row_count: int
    database_id: str
    resource_version: str
    verification: Literal["snapshot_export", "external_program_unverified"]


def _copy(reader, writer, context):
    digest = sha256()
    size = 0
    while True:
        if context.is_cancelled():
            raise CancelledError()
        block = reader.read(1024 * 1024)
        if not block:
            return digest.hexdigest(), size
        size += len(block)
        if size > MAX_DATASET_BYTES:
            raise ToolInputError("Parquet exceeds the managed exchange limit. Select fewer rows or columns.")
        digest.update(block)
        writer.write(block)


def _import_table(staged, path, checkpoint):
    # Never let DuckDB interpret a user path, glob, URL, or partition directory.
    with snapshot_writer(path, checkpoint, owned_parquet=staged) as db:
        relation = db.read_parquet(staged.resolve(strict=True).as_posix(), hive_partitioning=False)
        names, types = capture_schema(relation.description, "duckdb", native_copy=True)
        columns = tuple(WorkbookColumn(name=n, type=t, source_column=None)
                        for n, t in zip(names, types, strict=True))
        # Bound decompression work even when the input is highly compressible.
        row_bytes = 17 * len(names)
        db.register("incoming", relation.limit(MAX_DATASET_BYTES // row_bytes + 1))
        count, payload = measure_payload(db, "incoming", columns)
        if count * row_bytes + payload > MAX_DATASET_BYTES:
            raise ToolInputError("Output exceeds the 64 MiB snapshot budget. Project fewer columns or aggregate.")
        checkpoint()
        db.execute("CREATE TABLE main.data AS SELECT * FROM incoming")
        return columns, count


class DatasetExchangeTool(BaseTool[ExchangeInput, ExchangeOutput]):
    name = "dataset_exchange"
    group = "query"
    description = (
        "Exchange a Parquet file with the authorized project directory for Python, Polars or DuckDB. "
        "Export one prepared file or dataset_materialize database_id to a NEW basename ending in .parquet. "
        "This leaves a persistent local copy. Import a program's .parquet output only for managed SQL "
        "reuse as main.data, declaring its 1-4 input dataset IDs in database_ids. No paths or live DB IDs."
    )
    input_model = ExchangeInput
    output_model = ExchangeOutput
    presentation = ToolPresentation(title="在项目目录与数据集之间交换 Parquet", category="query")
    policy = ToolPolicy(requires_approval=True)
    execution = ToolExecutionSpec(
        backend="isolated_process", capabilities=("filesystem_read", "filesystem_write"),
        required_resources=(
            ToolResourceRequirement(kind=DATABASE_RESOURCE_KIND, selector_field="database_ids"),
            ToolResourceRequirement(kind=WORKSPACE, require_explicit_scope=True),
        ),
    )

    def __init__(self, store):
        self._store = store

    def run(self, tool_input: ExchangeInput, context: ExtensionToolRunContext) -> ExchangeOutput:
        exporting = tool_input.action == "export"
        if exporting and len(tool_input.database_ids) != 1:
            raise ToolInputError("Export one dataset per file.")
        workspace = context.require_one(WORKSPACE)
        parents = []
        bindings = []
        for index, uid in enumerate(tool_input.database_ids, 1):
            ref, parent = select_database(context, uid)
            if (not isinstance(parent, FileDatasetHandle) or isinstance(parent.source, ComputeBundleSource)
                    or parent.id != ref.id or parent.scope_version != ref.version):
                raise ToolInputError("Use a prepared file or a saved query snapshot from this conversation.")
            parents.append(parent)
            bindings.append(ComputeInputBinding(alias=f"s{index}", resource=ref,
                                                input_sha256=parent.file_sha256, input_rows=parent.row_count))
        handle = parents[0]
        if any((p.project_id, p.session_id) != (handle.project_id, handle.session_id) for p in parents):
            raise ToolInputError("The selected inputs belong to different conversations.")
        name = tool_input.filename
        # Match the owner's abandoned snapshot cleanup pattern even for tab_/wb_ inputs.
        staged = self._store.file_dataset_root / f"dataset_{handle.file_sha256[:32]}.{uuid4().hex}.parquet"
        try:
            if exporting:
                if any(c.type.upper() in {"HUGEINT", "INTERVAL", "TIME WITH TIME ZONE"} for c in handle.columns):
                    raise ToolInputError("Cast HUGEINT, INTERVAL or TIME WITH TIME ZONE explicitly before export.")
                write_dataset_parquet(handle, staged, "SELECT * FROM main.data")
                with staged.open("rb") as reader, workspace.exchange_file(name, export=True) as writer:
                    digest, size = _copy(reader, writer, context)
            else:
                with workspace.exchange_file(name, export=False) as reader, staged.open("xb") as writer:
                    digest, size = _copy(reader, writer, context)
                source = ParquetExchangeSource(inputs=tuple(bindings), workspace=context.scopes(WORKSPACE)[0],
                                               filename=name, parquet_sha256=digest)
                handle = publish_dataset(
                    self._store, source, identity=source.output_version(handle.project_id, handle.session_id),
                    project_id=handle.project_id, session_id=handle.session_id, label=name,
                    stage=lambda path, checkpoint: _import_table(staged, path, checkpoint),
                    cancelled=context.is_cancelled,
                )
        except ToolInputError:
            raise
        except FileExistsError as exc:
            raise ToolInputError("The destination already exists. Choose a new filename.") from exc
        except (OSError, ValueError, duckdb.Error) as exc:
            raise ToolInputError("Check the workspace binding, regular filename and Parquet data types.") from exc
        finally:
            staged.unlink(missing_ok=True)
        return ExchangeOutput(filename=name, sha256=digest, byte_count=size, row_count=handle.row_count,
                              database_id=handle.id, resource_version=handle.scope_version,
                              verification="snapshot_export" if exporting else "external_program_unverified")

    def project_observation(self, *, status, output, artifacts):
        if status != "success":
            return ToolObservationProjection(summary="Parquet 交换未完成。")
        exported = output["verification"] == "snapshot_export"
        return ToolObservationProjection(
            summary="已写入项目目录，可由本机程序读取。" if exported else "已导入 main.data，外部程序执行过程未经核验。",
            facts=output,
        )
