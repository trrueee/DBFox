"""Explicit human-operated Python exchange. DBFox never executes packet source."""
from concurrent.futures import CancelledError
from hashlib import sha256
import sqlite3
from time import monotonic, time
from typing import Literal
from uuid import uuid4

import duckdb
from dbfox_dlc_api import DlcOperationError, DlcOperationSpec, Field, ResourceScopeRef, ToolInputError

from .contracts import ComputeInputBinding, ManagedDatasetSource, PythonExchangeSource, WorkbookColumn
from .dataset_compute import NamedInput, DatasetRef, _Request, _authorized
from .dataset_materialization import publish_capture
from .python_exchange_wire import (
    BYTE_LIMIT, CELL_LIMIT, ROW_LIMIT, canonical_json, digest, encode, strict_json, unpack_table, validate_schema,
)
from .resource_kind import DATABASE_RESOURCE_KIND
from .workbook_query import open_workbook_query

_TTL = 1800
_MAX_OPEN = 16


class PrepareExchange(_Request):
    inputs: tuple[NamedInput, ...] = Field(min_length=1, max_length=4)
    program: str = Field(min_length=1, max_length=8192)
    mode: Literal["manual"]


class ExchangeKey(_Request):
    exchange_id: str = Field(pattern=r"^py_[0-9a-f]{32}$")


class ExchangeStatus(ExchangeKey):
    status: Literal["waiting", "cancelled", "imported", "expired"]
    expires_at: float


class PreparedExchange(ExchangeStatus):
    packet_sha256: str
    document: str
    dbfox_executes_code: Literal[False] = False


class ImportExchange(ExchangeKey):
    document: str = Field(min_length=1, max_length=BYTE_LIMIT)
    accepts_unverified_execution: Literal[True]


class ImportedExchange(DatasetRef):
    source: PythonExchangeSource
    row_count: int
    columns: tuple[WorkbookColumn, ...]
    sha256: str


def _error(code="PYTHON_EXCHANGE_REJECTED", status=409):
    raise DlcOperationError(code=code, status_code=status,
                            message="请检查当前会话、输入版本、包格式、确认状态和有效期。")


def _scope(context):
    if not context.project_id or not context.session_id:
        _error("PYTHON_EXCHANGE_SCOPE")
    return context.project_id, context.session_id


def _portable(handle, checkpoint):
    columns = [{"name": c.name, "type": c.type} for c in handle.columns]
    schema = validate_schema(columns)
    if handle.row_count > min(ROW_LIMIT, CELL_LIMIT // len(schema)):
        _error("PYTHON_EXCHANGE_BUDGET")
    records = []
    wire_bytes = len(canonical_json(columns))
    with open_workbook_query(handle) as conn:
        cursor = conn.execute("SELECT * FROM main.data")
        description = [(str(col[0]), str(col[1])) for col in cursor.description]
        extra = 0 if isinstance(handle.source, ManagedDatasetSource) else 1
        if (tuple(description[:len(schema)]) != schema or len(description) != len(schema) + extra
                or (extra and description[-1][0] != "__source_row")):
            _error("PYTHON_EXCHANGE_INPUT_CHANGED")
        while batch := cursor.fetchmany(32):
            for record in batch:
                checkpoint()
                encoded = [encode(cell, dtype) for cell, (_, dtype) in zip(record[:len(schema)], schema, strict=True)]
                wire_bytes += len(canonical_json(encoded)) + 1
                if wire_bytes > BYTE_LIMIT or len(records) >= handle.row_count:
                    _error("PYTHON_EXCHANGE_BUDGET")
                records.append(encoded)
    if len(records) != handle.row_count:
        _error("PYTHON_EXCHANGE_INPUT_CHANGED")
    return {"columns": columns, "rows": records}


def exchange_operations(store):
    def load(exchange_id, context, *, cancel=False):
        owner = _scope(context)
        with store._connect() as db, db:
            if cancel:
                db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status, expires_at, manifest FROM python_exchanges "
                             "WHERE id = ? AND project_id = ? AND session_id = ?",
                             (exchange_id, *owner)).fetchone()
            if row is None:
                _error("PYTHON_EXCHANGE_NOT_FOUND", 404)
            state = row["status"]
            if state == "waiting" and row["expires_at"] <= time():
                state = "expired"
            if state == "waiting" and cancel:
                db.execute("UPDATE python_exchanges SET status = 'cancelled' WHERE id = ?", (exchange_id,))
                state = "cancelled"
        return ExchangeStatus(exchange_id=exchange_id, status=state, expires_at=row["expires_at"]), row["manifest"]

    def prepare(data, context):
        owner = _scope(context)
        if not data.program.strip():
            _error("PYTHON_EXCHANGE_EMPTY_PROGRAM")
        if (len({item.alias for item in data.inputs}) != len(data.inputs)
                or len({item.database_id for item in data.inputs}) != len(data.inputs)):
            _error("PYTHON_EXCHANGE_DUPLICATE")
        deadline = monotonic() + 12

        def checkpoint():
            if monotonic() >= deadline:
                raise TimeoutError()

        handles = [_authorized(store, context, item) for item in data.inputs]
        proof = tuple(ComputeInputBinding(
            alias=item.alias, resource=ResourceScopeRef(kind=DATABASE_RESOURCE_KIND,
                                                        id=h.id, version=h.scope_version),
            input_sha256=h.file_sha256, input_rows=h.row_count,
        ) for item, h in zip(data.inputs, handles, strict=True))
        exchange_id = "py_" + uuid4().hex
        program_sha256 = sha256(data.program.encode()).hexdigest()
        expires = time() + _TTL
        input_tables = []
        total = 0
        for binding, handle in zip(proof, handles, strict=True):
            frame = _portable(handle, checkpoint)
            total += len(canonical_json(frame))
            if total > BYTE_LIMIT:
                _error("PYTHON_EXCHANGE_BUDGET")
            input_tables.append({"binding": binding.model_dump(mode="json"), "table": frame, "sha256": digest(frame)})
        body = {"format": "dbfox.python.inputs.v1", "exchange_id": exchange_id,
                "program_sha256": program_sha256, "program": data.program, "inputs": input_tables, "expires_at": expires}
        packet_sha = digest(body)
        document = canonical_json({**body, "packet_sha256": packet_sha})
        record = canonical_json({"program": data.program, "program_sha256": program_sha256,
                                 "packet_sha256": packet_sha,
                                 "inputs": [item.model_dump(mode="json") for item in proof]})
        with store._connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM retired_dataset_sessions WHERE id = ?", (owner[1],)).fetchone():
                _error("PYTHON_EXCHANGE_SCOPE")
            db.execute("DELETE FROM python_exchanges WHERE expires_at <= ? AND session_id = ?", (time() - _TTL, owner[1]))
            if db.execute("SELECT COUNT(*) FROM python_exchanges WHERE session_id = ? AND status = 'waiting' "
                          "AND expires_at > ?", (owner[1], time())).fetchone()[0] >= _MAX_OPEN:
                _error("PYTHON_EXCHANGE_BUDGET")
            for item in data.inputs:
                checkpoint()
                _authorized(store, context, item)
            db.execute("INSERT INTO python_exchanges VALUES (?,?,?,'waiting',?,?)", (exchange_id, *owner, expires, record))
        return PreparedExchange(exchange_id=exchange_id, status="waiting", expires_at=expires,
                                packet_sha256=packet_sha, document=document)

    def import_result(data, context):
        owner = _scope(context)
        ticket, stored = load(data.exchange_id, context)
        if ticket.status != "waiting":
            _error("PYTHON_EXCHANGE_CLOSED")
        record = strict_json(stored)
        output = strict_json(data.document)
        if (type(output) is not dict or set(output) != {
            "format", "exchange_id", "packet_sha256", "program_sha256", "table_sha256", "table",
        } or output["format"] != "dbfox.python.output.v1" or output["exchange_id"] != data.exchange_id
                or output["packet_sha256"] != record["packet_sha256"]
                or output["program_sha256"] != record["program_sha256"]
                or output["table_sha256"] != digest(output["table"])):
            _error("PYTHON_EXCHANGE_PROOF_MISMATCH")
        bindings = tuple(ComputeInputBinding.model_validate(item) for item in record["inputs"])
        for item in bindings:
            parent = _authorized(store, context, DatasetRef(database_id=item.resource.id,
                                                            resource_version=item.resource.version))
            if parent.file_sha256 != item.input_sha256 or parent.row_count != item.input_rows:
                _error("PYTHON_EXCHANGE_INPUT_CHANGED")
        source = PythonExchangeSource(exchange_id=data.exchange_id, inputs=bindings, packet_sha256=record["packet_sha256"],
                                      program_sha256=record["program_sha256"], table_sha256=output["table_sha256"])
        next_poll = 0.0

        def cancelled():
            nonlocal next_poll
            if monotonic() < next_poll:
                return False
            next_poll = monotonic() + 0.1
            try:
                return load(data.exchange_id, context)[0].status != "waiting"
            except DlcOperationError:
                return True

        def material(checkpoint):
            schema, rows = unpack_table(output["table"], checkpoint)
            return tuple(WorkbookColumn(name=name, type=dtype, source_column=None) for name, dtype in schema), rows

        handle = publish_capture(store, source, identity=source.output_version(*owner), project_id=owner[0],
                                 session_id=owner[1], capture=material, cancelled=cancelled,
                                 label="人工导入 Python 结果", compute_program=record["program"])
        return ImportedExchange(database_id=handle.id, resource_version=handle.scope_version, source=source,
                                row_count=handle.row_count, columns=handle.columns, sha256=handle.file_sha256)

    def op(name, input_type, output_type, fn, writes=False):
        def invoke(data, context):
            try:
                return fn(data, context)
            except (ValueError, KeyError, TypeError, OSError, TimeoutError, RecursionError,
                    sqlite3.Error, duckdb.Error, ToolInputError, CancelledError):
                _error()
        return DlcOperationSpec(name=f"datasets.python.{name}", input_model=input_type, output_model=output_type,
                                handler=invoke, scope="session",
                                capabilities=("filesystem_read", "filesystem_write") if writes else ("filesystem_read",),
                                max_output_bytes=10 * 1024 * 1024)

    return (
        op("prepare", PrepareExchange, PreparedExchange, prepare, True),
        op("status", ExchangeKey, ExchangeStatus, lambda data, context: load(data.exchange_id, context)[0]),
        op("cancel", ExchangeKey, ExchangeStatus, lambda data, context: load(data.exchange_id, context, cancel=True)[0], True),
        op("import", ImportExchange, ImportedExchange, import_result, True),
    )
