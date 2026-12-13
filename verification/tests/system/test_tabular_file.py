"""Native file-reader limits and immutable dataset publication."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import sqlite3
from threading import Barrier

import duckdb
import pytest

from dbfox_dlc_api import AttachmentResourceHandle, ToolInputError
from dlcs.dbfox_data.backend.store import DataStateStore
from dlcs.dbfox_data.backend.tabular_file import TabularFileService, _source_reader
from dlcs.dbfox_data.backend.workbook_query import open_workbook_query


def attachment(tmp_path: Path, name: str, content: bytes) -> AttachmentResourceHandle:
    path = tmp_path / "upload.blob"
    path.write_bytes(content)
    return AttachmentResourceHandle(
        id="attachment-fixture", session_id="owner-session", project_id="owner-project",
        display_name=name, media_type="application/octet-stream", byte_count=len(content),
        content_sha256=sha256(content).hexdigest(), path=path,
    )


@pytest.mark.parametrize(("name", "content"), [
    ("orders.csv", b""),
    ("orders.csv", b"sku,amount\n"),
    ("orders.csv", b"sku,SKU\n1,2\n"),
    ("orders.csv", b"sku,amount\n1,2\n3,4,5\n"),
    ("orders.json", b'[{"sku":"01","amount":}]'),
    ("orders.json", b'[{"sku":"01","amount":{"currency":"CNY"}}]'),
    ("orders.parquet", b"not a parquet file"),
    ("orders.xlsx", b"!"),
])
def test_invalid_or_empty_file_does_not_publish_dataset(tmp_path, name, content):
    store = DataStateStore(tmp_path / "data")
    source = attachment(tmp_path, name, content)
    with pytest.raises(ToolInputError) as exc:
        TabularFileService(store).prepare(source)
    assert str(source.path) not in str(exc.value)
    assert not list(store.file_dataset_root.glob("*"))


def test_oversize_input_and_materialized_row_limit(tmp_path):
    store = DataStateStore(tmp_path / "data")
    service = TabularFileService(store)
    large = attachment(tmp_path, "orders.csv", b"x" * (10 * 1024 * 1024 + 1))
    with pytest.raises(ToolInputError, match="10 MiB"):
        service.inspect(large)

    many = attachment(tmp_path, "orders.csv", b"quantity\n" + b"1\n" * 100_001)
    assert service.inspect(many).truncated
    with pytest.raises(ToolInputError, match="10 万行"):
        service.prepare(many)
    assert not list(store.file_dataset_root.iterdir())


def test_json_with_fields_after_the_inference_sample_does_not_publish_partial_rows(tmp_path):
    store = DataStateStore(tmp_path / "data")
    service = TabularFileService(store)
    data = b'{"quantity":1}\n' * 2500 + b'{"quantity":2,"unexpected_field":3}\n'
    source = attachment(tmp_path, "orders.jsonl", data)

    assert service.inspect(source).columns[0].name == "quantity"
    with pytest.raises(ToolInputError):
        service.prepare(source)
    assert not list(store.file_dataset_root.iterdir())


def test_cancelled_preparation_cleans_destination_and_rejects_changed_source(tmp_path):
    store = DataStateStore(tmp_path / "data")
    service = TabularFileService(store)
    source = attachment(tmp_path, "orders.csv", b"sku,amount\n0007,1.25\n")
    checks = iter([False, True])
    with pytest.raises(ToolInputError, match="取消"):
        service.prepare(source, cancelled=lambda: next(checks, True))
    assert not list(store.file_dataset_root.iterdir())
    source.path.write_bytes(b"sku,amount\n0007,1.27\n")
    with pytest.raises(ToolInputError, match="已更改"):
        service.inspect(source)


def test_failed_dataset_index_commit_cleans_file_and_allows_retry(tmp_path):
    store = DataStateStore(tmp_path / "data")
    service = TabularFileService(store)
    source = attachment(tmp_path, "orders.csv", b"sku,quantity\n0007,1\n")
    with sqlite3.connect(store.database_path) as db:
        db.executescript("""
            CREATE TABLE allowed_publish_keys (id TEXT PRIMARY KEY);
            CREATE TABLE publication_check (
                key TEXT REFERENCES allowed_publish_keys(id) DEFERRABLE INITIALLY DEFERRED
            );
            CREATE TRIGGER reject_publication AFTER INSERT ON file_datasets BEGIN
                INSERT INTO publication_check VALUES ('missing');
            END;
        """)

    with pytest.raises(sqlite3.IntegrityError):
        service.prepare(source)
    assert not list(store.file_dataset_root.iterdir())

    with sqlite3.connect(store.database_path) as db:
        assert db.execute("SELECT COUNT(*) FROM file_datasets").fetchone() == (0,)
        db.execute("DROP TRIGGER reject_publication")
    handle = service.prepare(source)
    store.check_file_dataset(handle)
    assert store.get_file_dataset(handle.id) == handle


def test_two_preparations_publish_one_authoritative_file(tmp_path, monkeypatch):
    store = DataStateStore(tmp_path / "data")
    service = TabularFileService(store)
    source = attachment(tmp_path, "orders.csv", b"sku,quantity\n0007,1\n")
    publish = store.publish_file_dataset
    arrivals = Barrier(2, timeout=15)

    def publish_together(handle, temporary):
        arrivals.wait()
        return publish(handle, temporary)

    monkeypatch.setattr(store, "publish_file_dataset", publish_together)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first, second = executor.map(service.prepare, [source, source])
    assert first == second == store.get_file_dataset(first.id)
    assert list(store.file_dataset_root.iterdir()) == [first.path]
    store.check_file_dataset(first)


def test_reader_only_opens_selected_attachment_and_published_dataset_has_no_external_access(tmp_path):
    store = DataStateStore(tmp_path / "data")
    service = TabularFileService(store)
    source = attachment(tmp_path, "orders.csv", b"sku,password,amount\n0007,example-value,1.25\n")
    other_file = tmp_path / "other.csv"
    other_file.write_bytes(b"item\nforeign\n")
    with _source_reader(source, lambda: False) as connection:
        assert connection.execute("SELECT current_setting('enable_external_access')").fetchone() == (False,)
        with pytest.raises(duckdb.PermissionException):
            connection.read_csv(str(other_file)).fetchall()
    assert service.inspect(source).sample_rows[0] == {
        "sku": "0007", "password": "[已隐藏]", "amount": "1.25",
    }
    handle = service.prepare(source)
    assert service.prepare(source) == handle
    assert service.prepare(replace(source, session_id="other-session")).id != handle.id
    with pytest.raises(ValueError, match="unavailable"):
        store.check_file_dataset(handle.model_copy(update={"path": tmp_path}))
    with open_workbook_query(handle) as connection:
        assert connection.execute("SELECT sku FROM data").fetchone() == ("0007",)
        assert connection.execute("SELECT current_setting('enable_external_access')").fetchone() == (False,)
        with pytest.raises(duckdb.PermissionException):
            connection.read_csv(str(source.path)).fetchall()
