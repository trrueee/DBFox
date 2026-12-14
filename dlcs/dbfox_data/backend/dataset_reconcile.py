"""One trusted Python recipe between a private SQL capture and a queryable dataset."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
import re
import sys
from typing import Any, Literal

import duckdb
from dbfox_dlc_api import (
    BaseTool, ExtensionToolRunContext, Field, ToolExecutionSpec, ToolInputError, ToolInputModel,
    ToolObservationProjection, ToolOutputModel, ToolPolicy, ToolPresentation,
    ToolResourceRequirement, ToolSemanticSpec,
)

from .connection import DataConnectionBoundary
from .contracts import FileDatasetHandle, ReconciledDatasetSource, ResultDatasetSource, WorkbookColumn
from .database_selection import select_database
from .dataset_materialization import publish_capture
from .resource_kind import DATABASE_RESOURCE_KIND
from .store import DataStateStore

_MAX_ROWS = 10_000
_MAX_KEY_CHARS = 256
_INTEGERS = frozenset({"TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT",
                       "UTINYINT", "USMALLINT", "UINTEGER", "UBIGINT"})


class DatasetReconcileInput(ToolInputModel):
    database_id: str = Field(pattern=r"^dataset_[0-9a-f]{32}$")
    resource_version: str = Field(pattern=r"^[0-9a-f]{64}$")
    record_column: str = Field(min_length=1, max_length=256)
    group_column: str = Field(min_length=1, max_length=256)
    value_column: str = Field(min_length=1, max_length=256)


class DatasetReconcileOutput(ToolOutputModel):
    database_id: str
    resource_version: str
    table: Literal["main.data"] = "main.data"
    row_count: int
    columns: tuple[WorkbookColumn, ...]
    sha256: str
    source: ReconciledDatasetSource


@dataclass
class _Group:
    rows: int = 0
    duplicates: int = 0
    missing: int = 0
    units: int = 0


def _reduce(
    cursor: Any,
    parent: FileDatasetHandle,
    source: ReconciledDatasetSource,
    checkpoint: Callable[[], None],
) -> tuple[tuple[WorkbookColumn, ...], list[tuple]]:
    # Only the trusted constant SELECT below reaches the DB. User column names
    # are resolved by exact position, never interpolated as SQL or Python.
    fields = [(name, str(dtype).upper()) for name, dtype, *_ in cursor.description]
    names = [name for name, _ in fields]
    requested = (source.record_column, source.group_column, source.value_column)
    if (fields != [(c.name, c.type) for c in parent.columns] or len(fields) != 3
            or len(set(requested)) != 3 or set(requested) != set(names)):
        raise ToolInputError("Select exactly three distinct, named snapshot columns: record, group and value.")
    record, group, value = (names.index(name) for name in requested)
    if fields[record][1] != "VARCHAR" or fields[group][1] != "VARCHAR":
        raise ToolInputError("Record and group keys must be text. Preserve original identifiers.")
    numeric = fields[value][1]
    decimal_type = re.fullmatch(r"DECIMAL\((\d+),(\d+)\)", numeric)
    if numeric not in _INTEGERS and not decimal_type:
        raise ToolInputError("Use an exact integer or DECIMAL amount; floating point and text are not accepted.")
    scale = int(decimal_type[2]) if decimal_type else 0
    factor = 10 ** scale
    seen: dict[str, tuple[str, int | None]] = {}
    groups: dict[str, _Group] = {}
    count = 0
    while (row := cursor.fetchone()) is not None:
        checkpoint()
        count += 1
        if count > min(_MAX_ROWS, source.input_rows):
            raise ToolInputError("Snapshot row budget or expected count exceeded.")
        key, label, amount = row[record], row[group], row[value]
        if any(not isinstance(v, str) or len(v) > _MAX_KEY_CHARS or not v.strip() for v in (key, label)):
            raise ToolInputError("Record and group keys require 1–256 characters and cannot be blank or NULL.")
        units = None
        if amount is not None:
            # Exact even above Python's default 28 significant Decimal digits.
            numerator, denominator = amount.as_integer_ratio()
            units, remainder = divmod(numerator * factor, denominator)
            if remainder or abs(units) >= 10**38:
                raise ToolInputError("The value cannot be represented exactly as a 38-digit decimal.")
        state = groups.setdefault(label, _Group())
        state.rows += 1
        if key in seen:
            if seen[key] != (label, units):
                raise ToolInputError("Conflicting values or groups for one record ID. Resolve before retrying.")
            state.duplicates += 1
            continue
        seen[key] = (label, units)
        if units is None:
            state.missing += 1
        else:
            state.units += units
    if count != source.input_rows:
        raise ToolInputError("The input row count does not match the snapshot.")

    output = []
    for label, state in sorted(groups.items()):
        checkpoint()
        if abs(state.units) >= 10**38:
            raise ToolInputError("Group sum exceeds the exact 38-digit output range.")
        unique = state.rows - state.duplicates
        known = Decimal(f"{state.units}e-{scale}") if state.missing < unique else None
        output.append((label, state.rows, unique, state.duplicates, state.missing,
                       known, None if state.missing else known))
    value_type = f"DECIMAL(38,{scale})"
    columns = tuple(WorkbookColumn(name=name, type=kind, source_column=None) for name, kind in (
        ("group_key", "VARCHAR"), ("input_rows", "BIGINT"), ("unique_rows", "BIGINT"),
        ("duplicate_rows", "BIGINT"), ("missing_values", "BIGINT"),
        ("known_sum", value_type), ("total", value_type),
    ))
    return columns, output


class DatasetReconcileTool(BaseTool[DatasetReconcileInput, DatasetReconcileOutput]):
    name = "dataset_reconcile"
    group = "result"
    description = (
        "Reduce exactly three columns from a dataset_materialize SQL snapshot (ID + version, <=10000 rows). "
        "Use a globally unique text record ID, text group, and exact integer/DECIMAL value. "
        "Count identical duplicates once; reject conflicting IDs. Query the new main.data via "
        "sql_validate then sql_execute_readonly. known_sum excludes NULLs; total is NULL if any are missing. "
        "The scope is only the captured SQL window, not necessarily the full source."
    )
    input_model = DatasetReconcileInput
    output_model = DatasetReconcileOutput
    policy = ToolPolicy(risk_level="safe")
    execution = ToolExecutionSpec(
        backend="isolated_process", timeout_seconds=45, recovery="retry_safe",
        capabilities=("filesystem_read", "filesystem_write"),
        required_resources=(ToolResourceRequirement(kind=DATABASE_RESOURCE_KIND, selector_field="database_id"),),
    )
    semantics = ToolSemanticSpec(produces=("dbfox.data.dataset",))
    presentation = ToolPresentation(title="按记录去重并汇总快照", category="query")

    def __init__(self, store: DataStateStore, connection: DataConnectionBoundary) -> None:
        self._store = store
        self._connection = connection

    def run(self, tool_input: DatasetReconcileInput, context: ExtensionToolRunContext) -> DatasetReconcileOutput:
        ref, parent = select_database(context, tool_input.database_id)
        if (not isinstance(parent, FileDatasetHandle) or not isinstance(parent.source, ResultDatasetSource)
                or parent.id != ref.id or parent.scope_version != ref.version or ref.version != tool_input.resource_version):
            raise ToolInputError("Use the exact authorized dataset_materialize snapshot ID and version.")
        if not 0 <= parent.row_count <= _MAX_ROWS:
            raise ToolInputError("This recipe accepts at most 10000 snapshot rows.")
        source = ReconciledDatasetSource(
            resource=ref, input_sha256=parent.file_sha256, input_rows=parent.row_count,
            result_artifact_id=parent.source.result_artifact_id, sql_artifact_id=parent.source.sql_artifact_id,
            query_fingerprint=parent.source.query_fingerprint, recipe="deduplicate_sum.v1",
            record_column=tool_input.record_column, group_column=tool_input.group_column,
            value_column=tool_input.value_column, python_version=sys.version.split()[0], duckdb_version=duckdb.__version__,
        )
        version = source.output_version(parent.project_id, parent.session_id)

        def capture(checkpoint):
            return self._connection.execute_readonly(
                parent, "SELECT * FROM main.data", invocation_id=context.invocation_id,
                cancellation_probe=context.is_cancelled,
                consume_cursor=lambda cursor: _reduce(cursor, parent, source, checkpoint),
            )

        try:
            handle = publish_capture(
                self._store, source, identity=version, project_id=parent.project_id,
                session_id=parent.session_id, capture=capture, cancelled=context.is_cancelled,
                label="去重汇总",
            )
        except (ValueError, KeyError) as exc:
            raise ToolInputError("The snapshot, its source or the derived dataset is unavailable.") from exc
        return DatasetReconcileOutput(
            database_id=handle.id, resource_version=handle.scope_version, row_count=handle.row_count,
            columns=handle.columns, sha256=handle.file_sha256, source=source,
        )

    def project_observation(self, *, status, output, artifacts):
        if status != "success":
            return ToolObservationProjection(summary="快照去重汇总未完成。")
        return ToolObservationProjection(
            summary=f"仅按快照内的记录汇总为 {output['row_count']} 组；有缺值的组不报告完整合计。",
            facts=output,
        )
