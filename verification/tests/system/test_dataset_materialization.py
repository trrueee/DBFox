"""Native Dataset values, publication recovery, and private storage boundaries."""

from concurrent.futures import CancelledError, ThreadPoolExecutor
from decimal import Decimal
from hashlib import sha256
import os
import sqlite3
from threading import Barrier
from time import time

import duckdb
import pytest

from dbfox_dlc_api import ATTACHMENT_RESOURCE_KIND, AttachmentResourceHandle, ResourceScopeRef, SessionResourceDiscoveryContext, ToolInputError
from dlcs.dbfox_data.backend.connection import DataConnectionBoundary
from dlcs.dbfox_data.backend.contracts import ResultDatasetSource
from dlcs.dbfox_data.backend.dataset_materialization import materialize_result
from dlcs.dbfox_data.backend.resource_kind import DATABASE_RESOURCE_KIND
from dlcs.dbfox_data.backend.store import DataStateStore
from dlcs.dbfox_data.backend.tabular_file import TabularFileService
from dlcs.dbfox_data.backend.workbook_query import WorkbookQueryError, open_workbook_query, validate_workbook_query


@pytest.fixture
def capture(tmp_path):
    store = DataStateStore(tmp_path / "data")
    content = b"sku,amount\n0007,12345678901234567890.12003456\n0008,\n"
    path = tmp_path / "orders.csv"
    path.write_bytes(content)
    attachment = AttachmentResourceHandle(
        id="attachment-id", session_id="owner-session", project_id="project-id", display_name=path.name,
        media_type="text/csv", byte_count=len(content), content_sha256=sha256(content).hexdigest(), path=path,
    )
    attached = TabularFileService(store).prepare(attachment)
    source = ResultDatasetSource(
        result_artifact_id="result-id", sql_artifact_id="sql-id", query_fingerprint="fixture-query",
        resource=ResourceScopeRef(kind=DATABASE_RESOURCE_KIND, id=attached.id, version=attached.scope_version),
    )
    def run(invocation="materialize-test", *, cancelled=lambda: False,
            sql="SELECT sku, CAST(amount AS DECIMAL(30,8)) AS value FROM main.data ORDER BY sku"):
        return materialize_result(
            store, DataConnectionBoundary(lambda *_: None), attached, source, sql=sql, parameters={}, session_id=attachment.session_id,
            invocation_id=invocation, cancelled=cancelled,
        )

    return store, attachment, attached, run


def test_native_dataset_lifecycle_survives_reopen_and_fails_closed(capture):
    store, attachment, attached, run = capture
    dataset = run()
    assert [(column.name, column.type) for column in dataset.columns] == [("sku", "VARCHAR"), ("value", "DECIMAL(30,8)")]
    with open_workbook_query(dataset) as db:
        assert db.execute("SELECT * FROM data").fetchall() == [
            ("0007", Decimal("12345678901234567890.12003456")), ("0008", None),
        ]
    assert dataset.byte_count == dataset.path.stat().st_size
    assert dataset.file_sha256 == sha256(dataset.path.read_bytes()).hexdigest()
    assert run() == dataset
    reopened = DataStateStore(store.database_path.parent)
    assert reopened.get_file_dataset(dataset.id) == dataset

    context = SessionResourceDiscoveryContext(
        session_id=dataset.session_id, project_id=dataset.project_id, input_boundary=1,
        resource_refs=(ResourceScopeRef(kind=ATTACHMENT_RESOURCE_KIND, id=attachment.id, version=attachment.content_sha256),),
    )
    assert {item.id for item in reopened.session_file_datasets(context)} == {dataset.id, attached.id}
    assert not reopened.session_file_datasets(context.model_copy(update={"session_id": "foreign"}))
    assert not reopened.session_file_datasets(context.model_copy(update={"resource_refs": ()}))

    damaged = bytearray(dataset.path.read_bytes())
    damaged[0] ^= 1
    dataset.path.write_bytes(damaged)
    with pytest.raises(ValueError, match="has changed"):
        run()
    assert dataset.path.read_bytes() == damaged
    reopened.retire_session(dataset.session_id)
    assert not dataset.path.exists() and not attached.path.exists()
    assert reopened.get_file_dataset(dataset.id) is None


def test_cancel_limits_and_unpublished_files(capture, monkeypatch):
    store, _, attached, run = capture
    checks = iter([False] * 4 + [True] * 10)
    with pytest.raises(CancelledError):
        run(cancelled=lambda: next(checks, True))
    import dlcs.dbfox_data.backend.dataset_materialization as materialization

    monkeypatch.setattr(materialization, "MAX_DATASET_ROWS", 1)
    with pytest.raises(ToolInputError, match="row or cell limit"):
        run()
    assert not list(store.file_dataset_root.glob("dataset_*"))

    abandoned = store.file_dataset_root / ("dataset_" + "a" * 32 + ".duckdb")
    open_temp = store.file_dataset_root / ("dataset_" + "b" * 32 + "." + "c" * 32 + ".tmp")
    abandoned.write_bytes(b"failed publication")
    open_temp.write_bytes(b"current attempt")
    expired = time() - 25 * 60 * 60
    os.utime(abandoned, (expired, expired))
    os.utime(attached.path, (expired, expired))
    DataStateStore(store.database_path.parent)
    assert not abandoned.exists() and open_temp.exists() and attached.path.exists()


def test_legacy_attachment_registration_is_migrated_in_place(capture):
    store, _, attached, _ = capture
    with sqlite3.connect(store.database_path) as db:
        db.executescript("""
            CREATE TABLE workbook_datasets (
                id TEXT PRIMARY KEY, session_id TEXT NOT NULL, project_id TEXT NOT NULL,
                source_attachment_id TEXT NOT NULL, source_sha256 TEXT NOT NULL,
                scope_version TEXT NOT NULL, handle_json TEXT NOT NULL
            );
            DROP TABLE file_datasets;
            DROP TABLE retired_dataset_sessions;
            PRAGMA user_version = 5;
        """)
        db.execute("INSERT INTO workbook_datasets VALUES (?, ?, ?, ?, ?, ?, ?)", (
            attached.id, attached.session_id, attached.project_id, attached.source.attachment_id,
            attached.source.content_sha256, attached.scope_version,
            attached.model_dump_json(exclude={"byte_count"}),
        ))
    reopened = DataStateStore(store.database_path.parent)
    assert reopened.get_file_dataset(attached.id) == attached
    reopened.check_file_dataset(attached)


def test_conversation_retirement_fences_inflight_publication(capture, monkeypatch):
    store, _, attached, run = capture
    original = store.publish_file_dataset

    def retire_before_publish(handle, temporary):
        store.retire_session(attached.session_id)
        return original(handle, temporary)

    monkeypatch.setattr(store, "publish_file_dataset", retire_before_publish)
    with pytest.raises(ValueError, match="retired"):
        run()
    assert not list(store.file_dataset_root.iterdir())


def test_failed_commit_and_concurrent_retry_share_one_dataset(capture, monkeypatch):
    store, _, _, run = capture
    with sqlite3.connect(store.database_path) as db:
        db.executescript("""
            CREATE TABLE valid_publication(id TEXT PRIMARY KEY);
            CREATE TABLE commit_check(id TEXT REFERENCES valid_publication(id) DEFERRABLE INITIALLY DEFERRED);
            CREATE TRIGGER fail_commit AFTER INSERT ON file_datasets BEGIN
                INSERT INTO commit_check VALUES ('missing');
            END;
        """)
    with pytest.raises(sqlite3.IntegrityError):
        run()
    assert not list(store.file_dataset_root.glob("dataset_*"))
    with sqlite3.connect(store.database_path) as db:
        db.execute("DROP TRIGGER fail_commit")

    original = store.publish_file_dataset
    barrier = Barrier(2, timeout=15)

    def publish(handle, temporary):
        barrier.wait()
        return original(handle, temporary)

    monkeypatch.setattr(store, "publish_file_dataset", publish)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.submit(run), pool.submit(run)
        left, right = first.result(), second.result()
    assert left == right
    assert list(store.file_dataset_root.glob("dataset_*")) == [left.path]


@pytest.mark.parametrize("sql", [
    "SELECT * FROM other_table",
    "SELECT * FROM read_csv('outside.csv')",
    "SELECT * FROM read_parquet('https://example.invalid/data.parquet')",
    "SELECT current_setting('enable_external_access') FROM main.data",
])
def test_managed_query_only_admits_its_table_and_analytical_functions(capture, sql):
    _, _, _, run = capture
    dataset = run()
    with pytest.raises(WorkbookQueryError):
        validate_workbook_query(sql)
    with open_workbook_query(dataset) as db:
        assert db.execute("SELECT current_setting('enable_external_access'), current_setting('autoload_known_extensions'), "
                          "current_setting('autoinstall_known_extensions'), current_setting('lock_configuration')").fetchone() == (
            False, False, False, True,
        )


def test_native_dataset_connection_is_read_only_and_denies_unapproved_file(capture):
    _, attachment, _, run = capture
    dataset = run()
    with open_workbook_query(dataset) as connection:
        with pytest.raises(duckdb.PermissionException):
            connection.execute("SELECT * FROM read_csv(?)", [str(attachment.path)])
        with pytest.raises(duckdb.InvalidInputException, match="read-only"):
            connection.execute("INSERT INTO data VALUES ('0009', 1)")
