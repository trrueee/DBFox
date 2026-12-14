"""Source-verified skill metadata, never an answer or a new execution grant."""
from __future__ import annotations

from contextlib import closing
from copy import deepcopy
import json
import sqlite3

import pytest

from dbfox_dlc_api import ResourceScopeRef, ToolInputError
from dlcs.dbfox_data.backend.catalog_tools import SchemaInspectTool
from dlcs.dbfox_data.backend.connection import DataConnectionBoundary
from dlcs.dbfox_data.backend.store import DataStateStore
from engine.tools.runtime import ToolRunContext
from engineering.local_job import canonical, digest
from verification.bench.capabilities.dbfox_data.commerce.job.fixture import create
from verification.bench.capabilities.dbfox_data.commerce.job.window import _register_guide
from verification.tests.bench.test_published_window import JOB, _call, _publish


@pytest.fixture(scope="module")
def published(tmp_path_factory):
    root = tmp_path_factory.mktemp("guide") / "jobs"
    create(root)
    return _publish(root, "base")


def _data(target):
    receipt = json.loads((target / "receipt.json").read_text(encoding="utf-8"))
    data = target / "runtime" / "dlcs" / "data" / "dbfox.data"
    table = receipt["tables"]["mart_day"]
    ref = ResourceScopeRef.model_validate(table["resource_ref"])
    store = DataStateStore(data)
    handle = store.resolve_project_database(receipt["dbfox_project"], ref.id)
    tool = SchemaInspectTool(store, DataConnectionBoundary(lambda *_: pytest.fail("Unexpected credential access")))

    def inspect(name="mart_day", database_id=ref.id):
        req = tool.input_model.model_validate({"database_id": database_id, "targets": [name]})
        context = ToolRunContext.for_invocation(
            request=None, tool_name="schema_inspect", invocation_id="read-guide",
            idempotency_key="read-guide", scope_refs=(ref,), resources={ref.canonical(): handle},
        )
        result = tool.run(req, context).model_dump(mode="json")
        facts = tool.project_observation(status="success", output=result, artifacts=[]).facts
        assert result.get("published_guide") == facts.get("published_guide")
        return facts

    return inspect, data, receipt, store, handle


def test_same_meaning_two_data_versions_and_reopened_receipt(published):
    target, record = published
    inspect, data, receipt, _, _ = _data(target)
    assert "published_guide" not in inspect("mart_stock")
    assert "published_guide" not in inspect("mart_day.local_day")
    guide = inspect("main.mart_day")["published_guide"]
    assert guide["job_id"] == receipt["job_id"] == record["job_id"]
    assert guide["model_sha256"] == record["plan"]["model_sha256"]
    assert (guide["name"], guide["version"], guide["status"]) == (
        "reconcile-net-sales", "1.0.0", "synthetic_checked",
    )
    assert (guide["currency"], guide["unit"], guide["offset"]) == ("CNY", "分", "+08:00")
    assert (guide["start_inclusive"], guide["end_inclusive"]) == ("2026-10-01", "2026-10-07")
    assert "不重设" in guide["method"] and "均不代表利润" in guide["method"]
    proof = json.loads(next((data / "published-windows-v1").glob("*.json")).read_text(encoding="utf-8"))
    assert guide["binding_sha256"] == proof["binding_sha256"] == digest(proof["binding"])
    assert guide["measures"] == proof["binding"]["measures"]
    assert not {"artifact_id", "session_id", "run_id", "rows", "inputs", "sql"} & guide.keys()
    assert len(canonical(guide).encode()) < 3072
    with pytest.raises(ToolInputError, match="not authorized"):
        inspect(database_id="another-source")
    corrected, _ = _publish(target.parent, "corrected")
    new = _data(corrected)[0]()["published_guide"]
    assert new["method"] == guide["method"]
    assert all(new[k] != guide[k] for k in ("guide_sha256", "binding_sha256", "job_id"))
    _call(JOB, "readback", target.parent, "--job-id", record["job_id"])
    assert _data(target)[0]()["published_guide"] == guide


@pytest.mark.parametrize("change", ["currency", "offset", "sql", "quality"])
def test_publisher_withholds_unverified_or_inapplicable_guide(published, tmp_path, change):
    target, record = published
    data = _data(target)[1]
    binding = json.loads(next((data / "published-windows-v1").glob("*.json")).read_text(encoding="utf-8"))["binding"]
    record = deepcopy(record)
    model = record["plan"]["model"]
    if change == "sql":
        model["sql_sha256"]["int_cohort"] = "0" * 64
    elif change == "quality":
        record["report"]["checks"]["trade_unique"] = 1
    else:
        model[change] = {"currency": "USD", "offset": "+09:00"}[change]
    _register_guide(tmp_path, binding, record)
    assert not (tmp_path / "published-guides-v1").exists()


def test_invalid_guide_never_overrides_valid_schema(published):
    target, _ = published
    inspect, data, _, _, _ = _data(target)
    path = next((data / "published-guides-v1").glob("*.json"))
    original = path.read_bytes()
    try:
        record = json.loads(original)
        for update in ({"status": "proposed"}, {"binding_sha256": "0" * 64}, {"raw_sql": "fake"}):
            invalid = {**record["guide"], **update}
            path.write_text(canonical({"guide": invalid, "guide_sha256": digest(invalid)}), encoding="utf-8")
            assert "published_guide" not in inspect()
        for invalid_bytes in (b"{", b"A" * 8193, original.replace(b"1.0.0", b"2.0.0")):
            path.write_bytes(invalid_bytes)
            assert "published_guide" not in inspect()
    finally:
        path.write_bytes(original)
    assert "published_guide" in inspect()


def test_guide_requires_projection_bytes_and_live_authorization(tmp_path):
    root = tmp_path / "jobs"
    create(root)
    target, record = _publish(root, "base")
    inspect, _, receipt, store, handle = _data(target)
    path = root / record["version_dir"] / "projection.sqlite"
    frozen = path.read_bytes()
    try:
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE mart_stock SET stock=15 WHERE sku='0007'")
        assert "published_guide" not in inspect()
    finally:
        path.write_bytes(frozen)
    assert "published_guide" in inspect()
    store.retire_session(receipt["tables"]["mart_day"]["session"])
    assert "published_guide" not in inspect()
    store.update_database(project_id=handle.project_id, database_id=handle.id, expected_generation=1,
                          database_name=str(path), display_name="renamed")
    with pytest.raises(ToolInputError):
        inspect()
    assert store.delete_database(handle.project_id, handle.id)
    with pytest.raises(ToolInputError):
        inspect()
