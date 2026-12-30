"""A reviewed application binds values to a fixed read, never to SQL text."""
from __future__ import annotations

from datetime import date, datetime, time, timezone
from decimal import Decimal
from hashlib import sha256
import json
import math
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from dbfox_dlc_api import DlcOperationError, DlcOperationSpec

Scalar = str | int | float | bool | None


class ApplicationQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    database_id: str = Field(min_length=1, max_length=256)
    resource_version: str | int
    sql: str = Field(min_length=1, max_length=50_000)
    parameters: dict[str, Scalar] = Field(default_factory=dict, max_length=64)
    fields: list[str] = Field(min_length=1, max_length=12)
    approval: str | None = None


class QueryResponse(BaseModel):
    rows: list[dict[str, Scalar]] | None = None
    fingerprint: str
    version: str
    observed_at: str | None = None
    review_sql: str | None = None


def _cell(value):
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, Decimal) or (isinstance(value, int) and abs(value) >= 2**53):
        return str(value)
    if value is None or isinstance(value, (str, int)) or (isinstance(value, float) and math.isfinite(value)):
        return value
    raise ValueError("Unsupported value")


def operation(store, tool):
    def execute(request: ApplicationQuery, context):
        invocation = context.invocation_id or "view_" + uuid4().hex
        def resolve():
            if not context.project_id or context.is_cancelled():
                raise PermissionError()
            ref = next((item.to_scope_ref() for item in store.list_resources(context.project_id)
                        if item.id == request.database_id and item.version == request.resource_version), None)
            if ref is None:
                raise PermissionError()
            return ref

        review = None
        try:
            ref = resolve()
            handle = store.resolve(ref)

            def approve(safe_sql):
                nonlocal review
                # The host displays the validator's exact statement before accepting.
                # Values may vary. Changing any part of the definition invalidates consent.
                scope = [context.project_id, ref.id, ref.version, request.sql, safe_sql,
                         sorted(request.parameters), request.fields]
                key = sha256(json.dumps(scope, ensure_ascii=False).encode()).hexdigest()
                if request.approval != key:
                    review = QueryResponse(fingerprint=key, version=str(ref.version), review_sql=safe_sql)
                    return False
                return resolve() == ref

            def consume(cursor, provenance):
                names = [column[0] for column in cursor.description]
                if names != request.fields or len(set(names)) != len(names):
                    raise ValueError("Output schema changed")
                rows = []
                size = 0
                while batch := cursor.fetchmany(256):
                    if context.is_cancelled():
                        raise PermissionError()
                    for row in batch:
                        item = dict(zip(names, map(_cell, row), strict=True))
                        size += len(json.dumps(item, ensure_ascii=False).encode())
                        if size > 4 * 1024 * 1024:
                            raise ValueError("Result too large")
                        rows.append(item)
                return QueryResponse(rows=rows, version=str(ref.version),
                                     fingerprint=provenance["dbfox.query_fingerprint"],
                                     observed_at=datetime.now(timezone.utc).isoformat())

            result = tool.stream(ref, handle, request.sql, invocation, context.is_cancelled,
                                 approve, consume, parameters=request.parameters)
            if resolve() != ref:
                raise PermissionError()
            return result
        except Exception:
            if review is not None and not context.is_cancelled():
                return review
            raise DlcOperationError(code="APPLICATION_QUERY_FAILED", status_code=409,
                                    message="无法完成只读查询，请核对权限、版本、参数、输出列和结果大小。") from None

    return DlcOperationSpec(name="query.application", scope="project", input_model=ApplicationQuery,
                            output_model=QueryResponse, handler=execute, cancel=tool.cancel,
                            capabilities=("network", "filesystem_read"), max_output_bytes=5 * 1024 * 1024)
