"""Credential-brokered direct database connections owned by dbfox.data."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import CancelledError
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
import re
import sqlite3
import threading
import time
from typing import Any, TypeVar, overload

import duckdb
from pymysql.constants import ER
from pymysql.cursors import SSCursor
from pymysql.err import MySQLError
from sqlalchemy import create_engine
from sqlalchemy.engine import Connection
from sqlalchemy.pool import NullPool
from sqlglot import exp
from dbfox_dlc_api import ToolInputError

from .connection_primitives import (
    existing_regular_file,
    network_driver_params,
    open_network_connection,
)
from .contracts import DatabaseHandle, FileDatasetHandle, QuerySourceHandle
from .dataset_limits import MAX_DATASET_BYTES
from .workbook_query import WorkbookQueryError, binding_diagnostic, open_workbook_query, validate_workbook_query
from .sql.dry_run_contracts import DryRunResult, classify_dry_run_error
from .sql.bound_parameters import render_dbapi_sql
from .sql.readonly_query import ReadonlyQueryError, parse_single_readonly_query
from .sql.result_limits import MAX_COLUMNS, QUERY_TIMEOUT_MS
from .sql.row_serializer import (
    DuplicateResultColumnsError,
    QueryExecutionResult,
    _fetch_and_serialize,
)


CursorResult = TypeVar("CursorResult")
CredentialGetter = Callable[[str, str], str | None]


def apply_mysql_statement_timeout(cursor: Any, timeout_ms: int) -> None:
    """Apply the server-side timeout supported by MySQL or MariaDB.

    MySQL uses ``max_execution_time`` in milliseconds; MariaDB uses
    ``max_statement_time`` in seconds. Only an unknown system variable permits
    trying the other setting. The driver retains separate socket limits.
    """
    for statement, value in (
        ("SET SESSION max_execution_time = %s", timeout_ms),
        ("SET SESSION max_statement_time = %s", timeout_ms / 1000.0),
    ):
        try:
            cursor.execute(statement, (value,))
            return
        except MySQLError as exc:
            if not exc.args or exc.args[0] != ER.UNKNOWN_SYSTEM_VARIABLE:
                raise


@dataclass
class _ActiveConnection:
    provider: str
    connection: Any
    interrupt_lock: threading.Lock = field(default_factory=threading.Lock)
    detached: bool = False


class DataConnectionBoundary:
    """Open short-lived connections without exposing secrets to tool code.

    Pooling and SSH are deliberately absent from this first System DLC cutover:
    a profile that requests an unsupported transport fails closed instead of
    retrying against a less secure endpoint.
    """

    def __init__(self, credential_getter: CredentialGetter) -> None:
        self._credential_getter = credential_getter
        self._active_lock = threading.RLock()
        self._active: dict[str, _ActiveConnection | None] = {}
        self._cancel_requested: set[str] = set()

    def cancel(self, invocation_id: str) -> None:
        """Interrupt only the connection owned by one Tool invocation."""

        normalized = str(invocation_id).strip()
        if not normalized:
            return
        with self._active_lock:
            if normalized not in self._active:
                return
            self._cancel_requested.add(normalized)
            active = self._active.get(normalized)
        if active is None or active.provider == "mysql":
            # PyMySQL connections are thread-affine. The owner closes after
            # server execution or bounded socket I/O returns.
            return
        with active.interrupt_lock:
            if active.detached:
                return
            try:
                if active.provider in ("sqlite", "duckdb"):
                    active.connection.interrupt()
                elif active.provider == "postgresql":
                    active.connection.cancel()
            except Exception:
                # A driver may already be returning from the read. Its owner
                # still sees the cancellation flag before publishing results.
                return

    def _reserve(self, invocation_id: str) -> str:
        normalized = str(invocation_id).strip()
        if not normalized:
            raise RuntimeError("Database execution requires an invocation identity.")
        with self._active_lock:
            if normalized in self._active:
                raise RuntimeError("Database invocation is already executing.")
            self._active[normalized] = None
        return normalized

    def _attach(self, invocation_id: str, provider: str, connection: Any) -> None:
        with self._active_lock:
            self._active[invocation_id] = _ActiveConnection(provider, connection)
            cancelled = invocation_id in self._cancel_requested
        if cancelled:
            self._detach(invocation_id)
            try:
                connection.close()
            except Exception:
                pass
            raise CancelledError("Database execution was cancelled.")

    def _detach(self, invocation_id: str) -> None:
        with self._active_lock:
            active = self._active.get(invocation_id)
        if active is not None:
            with active.interrupt_lock:
                active.detached = True

    def _is_cancelled(
        self,
        invocation_id: str,
        cancellation_probe: Callable[[], bool] | None,
    ) -> bool:
        with self._active_lock:
            requested = invocation_id in self._cancel_requested
        return requested or bool(cancellation_probe and cancellation_probe())

    def _release(self, invocation_id: str) -> None:
        with self._active_lock:
            self._active.pop(invocation_id, None)
            self._cancel_requested.discard(invocation_id)

    def explain(self, handle: QuerySourceHandle, sql: str, parameters: Mapping[str, Any] | None = None) -> DryRunResult:
        if isinstance(handle, FileDatasetHandle):
            try:
                validate_workbook_query(sql)
                with open_workbook_query(handle) as connection:
                    connection.execute("EXPLAIN " + sql)
                return DryRunResult(ok=True)
            except duckdb.BinderException as exc:
                return DryRunResult(ok=False, blocked_reason="schema_error",
                                    message=binding_diagnostic(handle, sql, exc))
            except WorkbookQueryError as exc:
                return DryRunResult(ok=False, blocked_reason="syntax_error", message=str(exc))
            except Exception:
                return DryRunResult(ok=False, blocked_reason="schema_error", message="Workbook query is unsupported or references unavailable data.")
        dialect = handle.dialect
        try:
            query = parse_single_readonly_query(sql, dialect)
        except ReadonlyQueryError as exc:
            return DryRunResult(
                ok=False,
                blocked_reason="syntax_error",
                message=str(exc),
            )

        if handle.profile.ssh_enabled:
            return DryRunResult(
                ok=False,
                blocked_reason="explain_unavailable",
                message="SSH database validation is not available in the Data System DLC yet.",
            )

        try:
            statement, values = render_dbapi_sql(sql, dialect, parameters)
            if dialect == "sqlite":
                self._explain_sqlite(handle, statement, values)
            elif dialect == "mysql":
                self._explain_mysql(handle, statement, values)
            elif dialect == "postgresql":
                self._explain_postgresql(handle, statement, values)
            else:
                return DryRunResult(
                    ok=False,
                    blocked_reason="explain_unavailable",
                    message="This database provider does not support EXPLAIN validation.",
                )
        except Exception as exc:
            reason = classify_dry_run_error(exc, dialect)
            if reason == "projection_mismatch":
                widths = [(len(op.left.selects), len(op.right.selects)) for op in query.find_all(exp.SetOperation)
                          if isinstance(op.left, exp.Query) and isinstance(op.right, exp.Query)
                          and len(op.left.selects) != len(op.right.selects)]
                detail = " Projected column counts (left, right): " + str(widths[:5]) if widths else ""
                return DryRunResult(False, reason, "Set operations need equal column counts." + detail)
            if reason == "function_unavailable":
                # Never expose driver text or names referenced inside a database view.
                label = "A function or operator"
                match = re.fullmatch(r"no such function: ([a-zA-Z_][a-zA-Z_0-9]{0,127})", str(exc))
                if dialect == "sqlite" and match:
                    names = {str(f.name if isinstance(f, exp.Anonymous) else f.sql_name()).lower()
                             for f in query.find_all(exp.Func)}
                    if match[1].lower() in names:
                        label = f"Function {match[1]}"
                return DryRunResult(False, reason, f"{label} is unavailable for these arguments in {dialect}. "
                                    "Check the signature or compute the expression downstream on query results.")
            if dialect == "sqlite" and reason == "schema_error":
                # Only point at simple identifiers already present in this statement.
                # Never pass driver text, view internals or connection details through.
                match = re.fullmatch(r"no such (column|table): ([\w.]{1,128})", str(exc))
                if match and match[2] in sql:
                    return DryRunResult(False, reason, f"Unknown {match[1]} {match[2]}.")
            return DryRunResult(
                ok=False,
                blocked_reason=reason,
                message=(
                    "SQL references unavailable database objects."
                    if reason == "schema_error"
                    else "SQL could not be validated by the database."
                    if reason == "syntax_error"
                    else "The database was unavailable for EXPLAIN validation."
                ),
            )
        return DryRunResult(ok=True)

    @overload
    def execute_readonly(
        self,
        handle: QuerySourceHandle,
        sql: str,
        *,
        invocation_id: str,
        cancellation_probe: Callable[[], bool] | None = None,
        parameters: Mapping[str, Any] | None = None,
        max_columns: int = MAX_COLUMNS,
    ) -> QueryExecutionResult: ...

    @overload
    def execute_readonly(
        self,
        handle: QuerySourceHandle,
        sql: str,
        *,
        invocation_id: str,
        cancellation_probe: Callable[[], bool] | None = None,
        parameters: Mapping[str, Any] | None = None,
        consume_cursor: Callable[[Any], CursorResult],
    ) -> CursorResult: ...

    def execute_readonly(
        self,
        handle: QuerySourceHandle,
        sql: str,
        *,
        invocation_id: str,
        cancellation_probe: Callable[[], bool] | None = None,
        parameters: Mapping[str, Any] | None = None,
        consume_cursor: Callable[[Any], CursorResult] | None = None,
        max_columns: int = MAX_COLUMNS,
    ) -> QueryExecutionResult | CursorResult:
        """Execute one already-admitted query through a read-only transaction."""

        def read_cursor(cursor: Any, connect_ms: int, execute_ms: int) -> QueryExecutionResult | CursorResult:
            if consume_cursor is not None:
                return consume_cursor(cursor)
            fetched = _fetch_and_serialize(cursor, row_mapper=self._row_mapper(cursor), max_columns=max_columns)
            return QueryExecutionResult.from_fetch_result(fetched, connect_ms=connect_ms, execute_ms=execute_ms)

        execution_id = self._reserve(invocation_id)
        dialect = handle.dialect
        try:
            if self._is_cancelled(execution_id, cancellation_probe):
                raise CancelledError("Database execution was cancelled.")
            parse_single_readonly_query(sql, dialect)
            executable_sql, bound_parameters = render_dbapi_sql(
                sql,
                dialect,
                parameters,
            )
            if isinstance(handle, FileDatasetHandle):
                validate_workbook_query(sql)
                return self._execute_workbook(
                    handle, executable_sql, execution_id, cancellation_probe, bound_parameters, read_cursor,
                )
            if handle.profile.ssh_enabled:
                raise RuntimeError(
                    "SSH database execution is not available in the Data System DLC yet."
                )
            if dialect == "sqlite":
                return self._execute_sqlite(
                    handle,
                    executable_sql,
                    execution_id,
                    cancellation_probe,
                    bound_parameters,
                    read_cursor,
                    stream=consume_cursor is not None,
                )
            if dialect == "mysql":
                return self._execute_mysql(
                    handle,
                    executable_sql,
                    execution_id,
                    cancellation_probe,
                    bound_parameters,
                    read_cursor,
                    stream=consume_cursor is not None,
                )
            if dialect == "postgresql":
                return self._execute_postgresql(
                    handle,
                    executable_sql,
                    execution_id,
                    cancellation_probe,
                    bound_parameters,
                    read_cursor,
                    stream=consume_cursor is not None,
                )
        except DuplicateResultColumnsError as exc:
            raise ToolInputError(str(exc)) from exc
        except (CancelledError, TimeoutError, ToolInputError):
            raise
        except Exception as exc:
            if self._is_cancelled(execution_id, cancellation_probe):
                raise CancelledError("Database execution was cancelled.") from exc
            if dialect == "mysql" and isinstance(exc, MySQLError) and (
                (exc.args and exc.args[0] in {ER.QUERY_TIMEOUT, ER.STATEMENT_TIMEOUT})
                or isinstance(exc.__cause__ or exc.__context__, TimeoutError)
            ):
                raise TimeoutError("The database query exceeded its time limit.") from exc
            if dialect == "postgresql" and getattr(exc, "pgcode", None) == "57014" and (
                getattr(getattr(exc, "diag", None), "message_primary", None)
                == "canceling statement due to statement timeout"
            ):
                raise TimeoutError("The database query exceeded its time limit.") from exc
            raise RuntimeError("Read-only database execution failed.") from exc
        finally:
            self._release(execution_id)
        raise RuntimeError("This database provider does not support read execution.")

    def _execute_workbook(self, handle, sql, invocation_id, cancellation_probe, parameters, read_cursor):
        started = time.perf_counter()
        connection = open_workbook_query(handle)
        connect_ms = int((time.perf_counter() - started) * 1000)
        self._attach(invocation_id, "duckdb", connection)
        timed_out = threading.Event()

        def interrupt_on_timeout() -> None:
            timed_out.set()
            connection.interrupt()

        timer = threading.Timer(QUERY_TIMEOUT_MS / 1000, interrupt_on_timeout)
        try:
            if self._is_cancelled(invocation_id, cancellation_probe):
                raise CancelledError("Workbook query was cancelled.")
            timer.start()
            execute_started = time.perf_counter()
            connection.execute(sql, dict(parameters))
            execute_ms = int((time.perf_counter() - execute_started) * 1000)
            result = read_cursor(connection, connect_ms, execute_ms)
            if self._is_cancelled(invocation_id, cancellation_probe):
                raise CancelledError("Workbook query was cancelled.")
            if timed_out.is_set():
                raise TimeoutError("The workbook query exceeded its time limit.")
            return result
        except Exception as exc:
            if timed_out.is_set() and not isinstance(exc, (CancelledError, TimeoutError)):
                raise TimeoutError("The workbook query exceeded its time limit.") from exc
            raise
        finally:
            timer.cancel()
            if timer.ident is not None:
                timer.join()
            self._detach(invocation_id)
            connection.close()

    @contextmanager
    def reflection_connection(
        self,
        handle: DatabaseHandle,
        *,
        invocation_id: str,
        cancellation_probe: Callable[[], bool] | None = None,
    ) -> Iterator[Connection]:
        """Yield a short-lived SQLAlchemy connection for official Inspector APIs."""

        execution_id = self._reserve(invocation_id)
        engine = None
        try:
            if handle.profile.ssh_enabled:
                raise RuntimeError(
                    "SSH catalog reflection is not available in the Data System DLC yet."
                )
            dialect = handle.profile.provider

            def creator() -> Any:
                raw: Any
                if self._is_cancelled(execution_id, cancellation_probe):
                    raise RuntimeError("Database catalog reflection was cancelled.")
                if dialect == "sqlite":
                    path = existing_regular_file(
                        handle.database.database_name,
                        label="SQLite",
                    )
                    raw = sqlite3.connect(
                        path.as_uri() + "?mode=ro",
                        timeout=5,
                        uri=True,
                    )
                    raw.execute("PRAGMA query_only = ON")
                    raw.set_progress_handler(
                        lambda: 1
                        if self._is_cancelled(execution_id, cancellation_probe)
                        else 0,
                        1_000,
                    )
                else:
                    host, port, username = self._require_network_fields(handle)
                    params = network_driver_params(
                        provider=dialect,
                        host=host,
                        port=port,
                        username=username,
                        database=handle.database.database_name,
                        config=handle.profile,
                    )
                    params["password"] = self._network_password(handle)
                    if dialect == "mysql":
                        params["autocommit"] = False
                    raw = open_network_connection(dialect, params)
                    if dialect == "postgresql":
                        raw.set_session(readonly=True, autocommit=False)
                    elif dialect == "mysql":
                        cursor = raw.cursor()
                        try:
                            cursor.execute("SET SESSION TRANSACTION READ ONLY")
                        finally:
                            cursor.close()
                self._attach(execution_id, dialect, raw)
                return raw

            driver = {
                "sqlite": "sqlite+pysqlite://",
                "mysql": "mysql+pymysql://",
                "postgresql": "postgresql+psycopg2://",
            }.get(dialect)
            if driver is None:
                raise RuntimeError("This database provider does not support catalog reflection.")
            engine = create_engine(driver, creator=creator, poolclass=NullPool)
            with engine.connect() as connection:
                try:
                    yield connection
                finally:
                    self._detach(execution_id)
        finally:
            if engine is not None:
                engine.dispose()
            self._release(execution_id)

    def _execute_sqlite(
        self,
        handle: DatabaseHandle,
        sql: str,
        invocation_id: str,
        cancellation_probe: Callable[[], bool] | None,
        parameters: Mapping[str, Any],
        read_cursor: Callable[[Any, int, int], CursorResult],
        *,
        stream: bool,
    ) -> CursorResult:
        started = time.perf_counter()
        path = existing_regular_file(handle.database.database_name, label="SQLite")
        connection = sqlite3.connect(path.as_uri() + "?mode=ro", timeout=5, uri=True)
        connect_ms = int((time.perf_counter() - started) * 1_000)
        self._attach(invocation_id, "sqlite", connection)
        deadline = time.monotonic() + QUERY_TIMEOUT_MS / 1_000
        connection.row_factory = sqlite3.Row
        if stream:
            connection.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_DATASET_BYTES)
        connection.set_progress_handler(
            lambda: 1
            if time.monotonic() >= deadline
            or self._is_cancelled(invocation_id, cancellation_probe)
            else 0,
            1_000,
        )
        try:
            connection.execute("PRAGMA query_only = ON")
            execute_started = time.perf_counter()
            cursor = connection.execute(sql, parameters)
            execute_ms = int((time.perf_counter() - execute_started) * 1_000)
            result = read_cursor(cursor, connect_ms, execute_ms)
            if self._is_cancelled(invocation_id, cancellation_probe):
                raise CancelledError("Database execution was cancelled.")
            return result
        except sqlite3.OperationalError as exc:
            if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT and time.monotonic() >= deadline:
                if not self._is_cancelled(invocation_id, cancellation_probe):
                    raise TimeoutError("The database query exceeded its time limit.") from exc
            raise
        finally:
            self._detach(invocation_id)
            connection.close()

    @staticmethod
    def _row_mapper(cursor: Any) -> Callable[[Any], dict[str, Any]]:
        columns = [str(column[0]) for column in cursor.description or ()]
        return lambda row: {
            column: row[index]
            for index, column in enumerate(columns)
        }

    def _execute_mysql(
        self,
        handle: DatabaseHandle,
        sql: str,
        invocation_id: str,
        cancellation_probe: Callable[[], bool] | None,
        parameters: Mapping[str, Any],
        read_cursor: Callable[[Any, int, int], CursorResult],
        *,
        stream: bool,
    ) -> CursorResult:
        host, port, username = self._require_network_fields(handle)
        params = network_driver_params(
            provider="mysql",
            host=host,
            port=port,
            username=username,
            database=handle.database.database_name,
            config=handle.profile,
        )
        params["password"] = self._network_password(handle)
        params["autocommit"] = False
        started = time.perf_counter()
        connection = open_network_connection("mysql", params)
        connect_ms = int((time.perf_counter() - started) * 1_000)
        self._attach(invocation_id, "mysql", connection)
        try:
            with ExitStack() as cursors:
                cursor = cursors.enter_context(connection.cursor())
                if self._is_cancelled(invocation_id, cancellation_probe):
                    raise CancelledError("Database execution was cancelled.")
                apply_mysql_statement_timeout(cursor, QUERY_TIMEOUT_MS)
                cursor.execute("START TRANSACTION READ ONLY")
                if self._is_cancelled(invocation_id, cancellation_probe):
                    raise CancelledError("Database execution was cancelled.")
                if stream:
                    cursor = connection.cursor(SSCursor)
                    # Closing the connection on an early limit avoids draining unread rows.
                execute_started = time.perf_counter()
                cursor.execute(sql, parameters or None)
                execute_ms = int((time.perf_counter() - execute_started) * 1_000)
                try:
                    result = read_cursor(cursor, connect_ms, execute_ms)
                except BaseException:
                    if stream:
                        connection.close()
                    raise
                if stream:
                    cursor.close()
                if self._is_cancelled(invocation_id, cancellation_probe):
                    raise CancelledError("Database execution was cancelled.")
                return result
        finally:
            self._detach(invocation_id)
            try:
                connection.rollback()
            except Exception:
                pass
            try:
                connection.close()
            except Exception:
                pass

    def _execute_postgresql(
        self,
        handle: DatabaseHandle,
        sql: str,
        invocation_id: str,
        cancellation_probe: Callable[[], bool] | None,
        parameters: Mapping[str, Any],
        read_cursor: Callable[[Any, int, int], CursorResult],
        *,
        stream: bool,
    ) -> CursorResult:
        host, port, username = self._require_network_fields(handle)
        params = network_driver_params(
            provider="postgresql",
            host=host,
            port=port,
            username=username,
            database=handle.database.database_name,
            config=handle.profile,
        )
        params["password"] = self._network_password(handle)
        started = time.perf_counter()
        connection = open_network_connection("postgresql", params)
        connect_ms = int((time.perf_counter() - started) * 1_000)
        self._attach(invocation_id, "postgresql", connection)
        try:
            connection.set_session(readonly=True, autocommit=False)
            with ExitStack() as cursors:
                cursor = cursors.enter_context(connection.cursor())
                if self._is_cancelled(invocation_id, cancellation_probe):
                    raise CancelledError("Database execution was cancelled.")
                cursor.execute("SET LOCAL statement_timeout = %s", (QUERY_TIMEOUT_MS,))
                if self._is_cancelled(invocation_id, cancellation_probe):
                    raise CancelledError("Database execution was cancelled.")
                if stream:
                    cursor = cursors.enter_context(connection.cursor(name=invocation_id))
                execute_started = time.perf_counter()
                cursor.execute(sql, parameters or None)
                execute_ms = int((time.perf_counter() - execute_started) * 1_000)
                result = read_cursor(cursor, connect_ms, execute_ms)
                if self._is_cancelled(invocation_id, cancellation_probe):
                    raise CancelledError("Database execution was cancelled.")
                return result
        finally:
            self._detach(invocation_id)
            try:
                connection.rollback()
            except Exception:
                pass
            try:
                connection.close()
            except Exception:
                pass

    def _explain_sqlite(self, handle: DatabaseHandle, sql: str, values: Mapping[str, Any]) -> None:
        path = existing_regular_file(
            handle.database.database_name,
            label="SQLite",
        )
        uri = path.as_uri() + "?mode=ro"
        connection = sqlite3.connect(uri, timeout=5, uri=True)
        try:
            connection.execute(f"EXPLAIN QUERY PLAN {sql}", values).fetchone()
        finally:
            connection.close()

    def _network_password(self, handle: DatabaseHandle) -> str:
        credential_ref = str(handle.profile.password_credential_ref or "").strip()
        if not credential_ref:
            raise RuntimeError("Database password credential is unavailable")
        secret = self._credential_getter(credential_ref, "datasource_password")
        if not secret:
            raise RuntimeError("Database password credential is unavailable")
        return secret

    @staticmethod
    def _require_network_fields(handle: DatabaseHandle) -> tuple[str, int, str]:
        profile = handle.profile
        if not profile.host or not profile.port or not profile.username:
            raise RuntimeError("Network database profile is incomplete")
        return profile.host, profile.port, profile.username

    def _explain_mysql(self, handle: DatabaseHandle, sql: str, values: Mapping[str, Any]) -> None:
        host, port, username = self._require_network_fields(handle)
        params = network_driver_params(
            provider="mysql",
            host=host,
            port=port,
            username=username,
            database=handle.database.database_name,
            config=handle.profile,
        )
        params["password"] = self._network_password(handle)
        params["autocommit"] = False
        connection = open_network_connection("mysql", params)
        try:
            with connection.cursor() as cursor:
                cursor.execute("START TRANSACTION READ ONLY")
                cursor.execute(f"EXPLAIN {sql}", values or None)
                cursor.fetchone()
        finally:
            try:
                connection.rollback()
            finally:
                connection.close()

    def _explain_postgresql(self, handle: DatabaseHandle, sql: str, values: Mapping[str, Any]) -> None:
        host, port, username = self._require_network_fields(handle)
        params = network_driver_params(
            provider="postgresql",
            host=host,
            port=port,
            username=username,
            database=handle.database.database_name,
            config=handle.profile,
        )
        params["password"] = self._network_password(handle)
        connection = open_network_connection("postgresql", params)
        try:
            connection.set_session(readonly=True, autocommit=False)
            with connection.cursor() as cursor:
                cursor.execute(f"EXPLAIN (FORMAT JSON) {sql}", values or None)
                cursor.fetchone()
        finally:
            try:
                connection.rollback()
            finally:
                connection.close()
