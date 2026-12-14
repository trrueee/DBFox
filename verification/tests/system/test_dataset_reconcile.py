"""Scope, precision, retries and failure isolation of the fixed Python dataset recipe."""
from concurrent.futures import CancelledError
from decimal import Decimal, localcontext
from hashlib import sha256
import sqlite3

import pytest
from pydantic import ValidationError

from dbfox_dlc_api import (
    ATTACHMENT_RESOURCE_KIND, AttachmentResourceHandle, ResourceScopeRef,
    SessionResourceDiscoveryContext, ToolInputError,
)
from dlcs.dbfox_data.backend.connection import DataConnectionBoundary
from dlcs.dbfox_data.backend.contracts import ResultDatasetSource
from dlcs.dbfox_data.backend.dataset_materialization import materialize_result
from dlcs.dbfox_data.backend.dataset_reconcile import DatasetReconcileInput, DatasetReconcileTool
from dlcs.dbfox_data.backend.resource_kind import DATABASE_RESOURCE_KIND
from dlcs.dbfox_data.backend.store import DataStateStore
from dlcs.dbfox_data.backend.tabular_file import TabularFileService
from dlcs.dbfox_data.backend.workbook_query import open_workbook_query
from engine.tools.runtime import ToolRunContext


def _ref(handle):
    return ResourceScopeRef(kind=DATABASE_RESOURCE_KIND, id=handle.id, version=handle.scope_version)


def _read(handle):
    with open_workbook_query(handle) as db:
        return db.execute("SELECT * FROM main.data ORDER BY group_key").fetchall()


@pytest.fixture
def capture(tmp_path):
    store = DataStateStore(tmp_path / "data")
    connection = DataConnectionBoundary(lambda *_: None)

    def prepare(rows, *, result="sql-a", dtype="DECIMAL(38,8)", where=""):
        path = tmp_path / f"{result}.csv"
        data = ("id,sku,amount\n" + rows).encode()
        path.write_bytes(data)
        attached = TabularFileService(store).prepare(AttachmentResourceHandle(
            id=result, session_id="owner", project_id="project", display_name=path.name, media_type="text/csv",
            byte_count=len(data), content_sha256=sha256(data).hexdigest(), path=path,
        ))
        source = ResultDatasetSource(
            result_artifact_id="result-" + result, sql_artifact_id=result, query_fingerprint="query-" + result,
            resource=_ref(attached),
        )
        return materialize_result(
            store, connection, attached, source, session_id="owner", invocation_id="capture-" + result,
            sql=f"SELECT CAST(amount AS {dtype}) AS amount, id, sku FROM main.data {where}",
            parameters={}, cancelled=lambda: False,
        )

    def run(parent, *, authorized=True, cancelled=lambda: False, **args):
        payload = DatasetReconcileInput.model_validate({
            "database_id": parent.id, "resource_version": parent.scope_version,
            "record_column": "id", "group_column": "sku", "value_column": "amount", **args,
        })
        ref = _ref(parent)
        context = ToolRunContext(
            invocation_id="call-" + parent.id, idempotency_key="test",
            cancellation_probe=cancelled, scope_refs=(ref,) if authorized else (),
            resolved_resources={ref.canonical(): store.resolve(ref)} if authorized else {},
        )
        return DatasetReconcileTool(store, connection).run(payload, context)

    return store, prepare, run


def test_exact_values_versions_scope_reopen_and_retirement(capture):
    store, prepare, run = capture
    parent = prepare(
        "A,0007,123456789012345678901234567890.12345678\n"
        "A,0007,123456789012345678901234567890.12345678\nB,0007,-0.00000001\n"
        "C,7,\nD,7,0\nE,缺失,\nE,缺失,\nF,0,0\n"
    )
    with localcontext() as context:
        context.prec = 3
        receipt = run(parent)
    assert receipt == run(parent)
    assert sha256(parent.path.read_bytes()).hexdigest() == parent.file_sha256
    assert receipt.source.input_sha256 == parent.file_sha256
    assert receipt.source.resource == _ref(parent)
    assert receipt.source.python_version and receipt.source.duckdb_version
    assert receipt.source.sql_artifact_id == parent.source.sql_artifact_id
    assert receipt.source.result_artifact_id == parent.source.result_artifact_id
    assert receipt.source.query_fingerprint == parent.source.query_fingerprint
    assert "1234567890" not in receipt.model_dump_json()
    revised = run(prepare("A,0007,1.25\n", result="sql-b"))
    assert revised.resource_version != receipt.resource_version and revised.database_id != receipt.database_id
    reopened = DataStateStore(store.database_path.parent)
    result = reopened.resolve_artifact_database(receipt.database_id, receipt.resource_version)
    assert receipt.sha256 == sha256(result.path.read_bytes()).hexdigest()
    assert result.catalog_table()["columns_count"] == len(result.catalog_columns()) == 7
    assert result.columns[-1].type == "DECIMAL(38,8)"
    precise = Decimal("123456789012345678901234567890.12345677")
    assert _read(result) == [
        ("0", 1, 1, 0, 0, Decimal("0"), Decimal("0")),
        ("0007", 3, 2, 1, 0, precise, precise),
        ("7", 2, 2, 0, 1, Decimal("0"), None),
        ("缺失", 2, 1, 1, 1, None, None),
    ]
    updated = reopened.resolve_artifact_database(revised.database_id, revised.resource_version)
    assert _read(updated)[0][-1] == Decimal("1.25")
    with pytest.raises(ValueError, match="version"):
        reopened.resolve_artifact_database(receipt.database_id, revised.resource_version)
    attached = store.resolve(parent.source.resource).source
    context = SessionResourceDiscoveryContext(
        session_id="owner", project_id="project", input_boundary=1,
        resource_refs=(ResourceScopeRef(kind=ATTACHMENT_RESOURCE_KIND, id=attached.attachment_id,
                                       version=attached.content_sha256),),
    )
    visible = {x.id for x in reopened.session_file_datasets(context)}
    assert result.id in visible and updated.id not in visible
    for update in [{"session_id": "foreign"}, {"project_id": "foreign"}, {"resource_refs": ()}]:
        assert not reopened.session_file_datasets(context.model_copy(update=update))
    reopened.retire_session(parent.session_id)
    assert not result.path.exists() and not parent.path.exists() and not updated.path.exists()


@pytest.mark.parametrize(("rows", "dtype", "reason"), [
    ("a,x,4\na,x,5\n", "INTEGER", "Conflicting"),
    ("a,x,4\na,y,4\n", "BIGINT", "Conflicting"),
    ("a,x,\na,x,0\n", "INTEGER", "Conflicting"),
    ("a,x,4\n", "DOUBLE", "floating point"),
    ("a,x,4\n", "VARCHAR", "floating point"),
    (",x,4\n", "INTEGER", "blank"),
    ("a,,4\n", "INTEGER", "blank"),
    ("a," + "x" * 257 + ",4\n", "INTEGER", "characters"),
    ("a,x," + "9" * 38 + "\nb,x,1\n", "DECIMAL(38,0)", "38-digit"),
])
def test_invalid_inputs_do_not_publish(capture, rows, dtype, reason):
    store, prepare, run = capture
    parent = prepare(rows, dtype=dtype)
    before = set(store.file_dataset_root.iterdir())
    with pytest.raises(ToolInputError, match=reason):
        run(parent)
    assert set(store.file_dataset_root.iterdir()) == before


def test_no_authority_version_or_code_shortcuts(capture):
    store, prepare, run = capture
    parent = prepare("a,x,4\n", dtype="INTEGER")
    before = set(store.file_dataset_root.iterdir())
    with pytest.raises(ToolInputError, match="authorized"):
        run(parent, authorized=False)
    with pytest.raises(ToolInputError, match="version"):
        run(parent, resource_version="0" * 64)
    for invalid in [{"code": "unused"}, {"path": "unused"}, {"sql": "unused"}]:
        with pytest.raises(ValidationError):
            run(parent, **invalid)
    for bad in ["amount", "absent", "aggregate(amount)"]:
        with pytest.raises(ToolInputError, match="three distinct"):
            run(parent, group_column=bad)
    with pytest.raises(CancelledError):
        run(parent, cancelled=lambda: True)
    assert set(store.file_dataset_root.iterdir()) == before
    output = run(parent)
    assert _read(store.get_file_dataset(output.database_id)) == [("x", 1, 1, 0, 0, Decimal(4), Decimal(4))]


def test_empty_typed_input_is_not_a_zero_group(capture):
    store, prepare, run = capture
    parent = prepare("a,x,4\n", where="WHERE 1=0")
    output = run(parent)
    assert output.row_count == 0 and _read(store.get_file_dataset(output.database_id)) == []


@pytest.mark.parametrize("target", ["input", "output", "receipt"])
def test_reopen_after_tamper_fails_closed(capture, target):
    store, prepare, run = capture
    parent = prepare("a,x,4\n")
    receipt = run(parent)
    output = store.get_file_dataset(receipt.database_id)
    if target == "receipt":
        changed = output.model_copy(update={"source": receipt.source.model_copy(update={"value_column": "other"})})
        with sqlite3.connect(store.database_path) as db:
            db.execute("UPDATE file_datasets SET handle_json=? WHERE id=?", (changed.model_dump_json(), output.id))
    else:
        (parent if target == "input" else output).path.write_bytes(b"changed")
    with pytest.raises(ValueError):
        store.resolve(_ref(output))
    with pytest.raises((ToolInputError, ValueError)):
        run(parent)


def test_isolated_failure_preserves_prior_version(capture, monkeypatch):
    store, prepare, run = capture
    first = run(prepare("a,x,12\n"))
    second = prepare("b,y,33\n", result="sql-b")
    before = set(store.file_dataset_root.iterdir())

    def reject(*args):
        raise RuntimeError("fixture publication failure")

    monkeypatch.setattr(store, "publish_file_dataset", reject)
    with pytest.raises(RuntimeError, match="fixture publication failure"):
        run(second)
    assert set(store.file_dataset_root.iterdir()) == before
    assert _read(store.get_file_dataset(first.database_id))[0][-1] == Decimal("12")


def test_explicit_row_budget_and_cancellation_before_publish(capture, monkeypatch):
    import dlcs.dbfox_data.backend.dataset_reconcile as recipe
    import dlcs.dbfox_data.backend.dataset_materialization as materialization

    store, prepare, run = capture
    parent = prepare("a,x,1\nb,x,2\n")
    before = set(store.file_dataset_root.iterdir())
    with monkeypatch.context() as limited:
        limited.setattr(recipe, "_MAX_ROWS", 1)
        with pytest.raises(ToolInputError, match="at most"):
            run(parent)
    written = False
    original = materialization._write_snapshot

    def cancel_after_staging(*args):
        nonlocal written
        original(*args)
        written = True

    monkeypatch.setattr(materialization, "_write_snapshot", cancel_after_staging)
    with pytest.raises(CancelledError):
        run(parent, cancelled=lambda: written)
    assert written and set(store.file_dataset_root.iterdir()) == before


def test_different_recipe_columns_get_distinct_versions(capture):
    store, prepare, run = capture
    parent = prepare("a,x,1\nb,y,2\n")
    first = run(parent)
    swapped = run(parent, record_column="sku", group_column="id")
    assert first.resource_version != swapped.resource_version
    assert [row[0] for row in _read(store.get_file_dataset(first.database_id))] == ["x", "y"]
    assert [row[0] for row in _read(store.get_file_dataset(swapped.database_id))] == ["a", "b"]
