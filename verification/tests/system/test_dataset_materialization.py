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

    monkeypatch.setattr(materialization, "MAX_DATASET_BYTES", 1)
    with pytest.raises(ToolInputError, match="snapshot budget"):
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


def test_decimal_batches_widen_without_rounding():
    from dlcs.dbfox_data.backend.dataset_materialization import _capture

    class Cursor:
        description = [("amount", None)]
        batches = iter([[(None,)], [(Decimal("0.02"),)], [(Decimal("12345678901234567890.12345678"),)], []])

        def fetchmany(self, size):
            return next(self.batches)

    with duckdb.connect() as db:
        columns, count = _capture(Cursor(), "postgresql", lambda: None, db)
        assert count == 3 and columns[0].type == "DECIMAL(28,8)"
        assert db.execute("SELECT sum(amount) FROM main.data").fetchone()[0] == Decimal("12345678901234567890.14345678")


def test_parquet_output_uses_logical_bytes_not_preview_rows(tmp_path, monkeypatch):
    from dlcs.dbfox_data.backend import parquet_exchange as exchange

    staged = tmp_path / "result.parquet"
    with duckdb.connect() as db:
        db.sql("SELECT i, repeat('x', 40) AS note FROM range(100001) t(i)").write_parquet(str(staged))
    target = tmp_path / "dataset.duckdb"
    _, count = exchange._import_table(staged, target, lambda: None)
    assert count == 100001
    with duckdb.connect(str(target), read_only=True) as db:
        assert db.execute("SELECT max(i) FROM main.data").fetchone() == (100000,)
    # Compressed file and fixed slots fit separately. Expanded strings do not.
    monkeypatch.setattr(exchange, "MAX_DATASET_BYTES", 4_000_000)
    assert staged.stat().st_size < exchange.MAX_DATASET_BYTES
    with pytest.raises(ToolInputError, match="snapshot budget"):
        exchange._import_table(staged, tmp_path / "overflow.duckdb", lambda: None)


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


def test_native_bundle_keeps_typed_columns_without_pulling_rows_into_python(capture, monkeypatch):
    from dlcs.dbfox_data.backend import dataset_compute as compute, dataset_materialization as material

    store, _, attached, run = capture
    snapshot = run(sql='SELECT sku AS "a""b", CAST(amount AS DECIMAL(30,8)) AS price FROM data')
    empty = run("empty", sql="SELECT sku FROM data WHERE 1=0")
    inputs = [attached, snapshot, empty]
    request = compute.ComputeRequest(language="sql", inputs=[
        compute.NamedInput(alias=f"s{i}", database_id=h.id, resource_version=h.scope_version)
        for i, h in enumerate(inputs)
    ], program='SELECT s1.price FROM s0 JOIN s1 ON s0.sku=s1."a""b" LEFT JOIN s2 ON s0.sku=s2.sku')
    monkeypatch.setattr(material, "_write_snapshot", lambda *_: pytest.fail("Python row replay"))
    bundle, _ = compute.prepare_compute_bundle(store, request, inputs, cancelled=lambda: False)
    assert bundle.row_count == 4
    assert bundle.source.policy == "bounded-duckdb.v2"
    old = type(bundle.source).model_validate({**bundle.source.model_dump(), "policy": "bounded-duckdb.v1"})
    assert old.output_version(bundle.project_id, bundle.session_id) != bundle.scope_version
    with open_workbook_query(bundle) as con:
        assert con.execute("SELECT * FROM data ORDER BY input_index, v0_0, v1_0").fetchall() == [
            (0, "0007", "12345678901234567890.12003456", None, None, None),
            (0, "0008", None, None, None, None),
            (1, None, None, "0007", Decimal("12345678901234567890.12003456"), None),
            (1, None, None, "0008", None, None),
        ]
        allowed, = con.execute("SELECT current_setting('allowed_paths')").fetchone()
        assert all(h.path.as_posix() not in allowed for h in inputs)
        with pytest.raises(duckdb.Error):
            con.execute("SELECT * FROM src0.main.data")


def test_native_bundle_rejects_changed_inputs_and_cleans_staging(capture, monkeypatch):
    from dbfox_dlc_api import DlcOperationError
    from dlcs.dbfox_data.backend import dataset_compute as compute

    store, _, attached, run = capture
    snapshot = run()
    inputs = [attached, snapshot]
    request = compute.ComputeRequest(language="sql", inputs=[
        compute.NamedInput(alias=f"s{i}", database_id=h.id, resource_version=h.scope_version)
        for i, h in enumerate(inputs)
    ], program="SELECT COUNT(*) FROM s0 JOIN s1 USING(sku)")
    before = set(store.file_dataset_root.iterdir())

    def bind(parents, cancel=lambda: False):
        compute.prepare_compute_bundle(store, request, parents, cancelled=cancel)

    with pytest.raises(DlcOperationError) as error:
        bind([attached, snapshot.model_copy(update={"row_count": 80})])
    assert error.value.code == "COMPUTE_INPUT_CHANGED"
    with monkeypatch.context() as limited:
        limited.setattr(compute, "MAX_DATASET_BYTES", 4 * 5 * 17 + 1)
        with pytest.raises(DlcOperationError):
            bind(inputs)
    with pytest.raises(CancelledError):
        bind(inputs, lambda: any(store.file_dataset_root.glob("*.tmp")))
    assert set(store.file_dataset_root.iterdir()) == before
    snapshot.path.with_suffix(".duckdb.wal").write_bytes(b"unverified")
    with pytest.raises(ToolInputError, match="journal"):
        bind(inputs)


def test_native_writer_locks_access_and_attaches_only_readonly(capture, tmp_path):
    from dlcs.dbfox_data.backend.dataset_materialization import snapshot_writer

    _, attachment, _, run = capture
    snapshot = run()
    with snapshot_writer(tmp_path / "stage.tmp", lambda: None, inputs=[snapshot]) as con:
        assert con.execute("SELECT current_setting('enable_external_access'), "
                           "current_setting('lock_configuration')").fetchone() == (False, True)
        with pytest.raises(duckdb.PermissionException):
            con.execute("SELECT * FROM read_csv(?)", [str(attachment.path)])
        with pytest.raises(duckdb.Error, match="read-only"):
            con.execute("DELETE FROM src0.main.data")
