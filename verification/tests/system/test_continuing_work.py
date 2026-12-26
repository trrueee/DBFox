from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from engine.agent.repositories.session import SessionRepository
from engine.continuing import Plan, Scheduler, authorized, manage, next_due
from engine.models import AgentRun, AgentSession, ContinuingTask, Project


def setup_task(db, snapshot, **changes):
    db.add(Project(id="ours", name="Work"))
    db.commit()
    db.add(AgentSession(id="s", project_id="ours", title="thread"))
    db.commit()
    admission = SessionRepository(db).admit(
        session_id="s",
        resource_refs=(),
        content="follow up",
        idempotency_key="initial",
        llm_credential_id="cred",
        api_base=None,
        model_name="model",
        request_payload={},
    )
    origin = db.get(AgentRun, admission.run_id)
    origin.status = "running"
    task = manage(
        db,
        origin.id,
        {"action": "propose", "plan": {"goal": "check", "delay_minutes": 1, "repeat": "daily", **changes}},
        snapshot,
    )
    origin.status = "completed"
    db.commit()
    service = Scheduler(sessionmaker(bind=db.get_bind()), Mock(), snapshot)
    service.tick(task["id"], 10**10)
    service.coordinator.wake.assert_not_called()
    service.decide(task["id"], task["revision"], "start")
    with pytest.raises(ValueError):
        service.decide(task["id"], task["revision"], "start")
    db.expire_all()
    return service, task["id"], db.get(ContinuingTask, task["id"]).due


def test_atomic_wake_and_recovery(db_session):
    db = db_session
    snapshot = SimpleNamespace(resource_providers=(), session_resource_contributions=())
    service, key, due = setup_task(db, snapshot)
    service.tick(key, due - 1)
    service.coordinator.wake.assert_not_called()
    service.tick(key, due + 200000)
    service.coordinator.wake.assert_called_once_with("s")
    restarted = Scheduler(service.factory, Mock(), snapshot)
    restarted.tick(key, due + 200001)
    restarted.coordinator.wake.assert_not_called()
    db.expire_all()
    task = db.get(ContinuingTask, key)
    run = db.get(AgentRun, task.run_id)
    assert run.status == "queued" and authorized(db, run, snapshot).id == key
    assert len(list(db.scalars(select(AgentRun)))) == 2
    run.status = "running"
    with pytest.raises(ValueError):
        manage(db, run.id, {"action": "propose"}, snapshot)
    manage(db, run.id, {"action": "finish", "summary": "done"}, snapshot)
    run.status = "completed"
    db.commit()
    restarted.tick(key, due + 200002)
    db.expire_all()
    assert task.status == "completed" and task.notice == "done"


def test_sql_condition_without_model_and_revocation(db_session, tmp_path):
    from verification.tests.system.test_catalog_knowledge import Catalog

    db = db_session
    catalog = Catalog(tmp_path, "CREATE TABLE readings(id INTEGER);", "readings")
    service, key, due = setup_task(
        db, catalog.snapshot, check={"database": catalog.db, "sql": "SELECT COUNT(id) AS ready FROM readings"}
    )
    service.tick(key, due)
    db.expire_all()
    task = db.get(ContinuingTask, key)
    assert task.status == "scheduled" and task.due > due
    service.coordinator.wake.assert_not_called()
    catalog.execute("INSERT INTO readings VALUES (1)")
    service.tick(key, task.due)
    service.coordinator.wake.assert_called_once_with("s")
    db.expire_all()
    run = db.get(AgentRun, task.run_id)
    service.decide(key, task.revision, "pause")
    db.expire_all()
    assert run.cancel_requested and task.status == "paused"
    with pytest.raises(ValueError):
        authorized(db, run, catalog.snapshot)


def test_month_end_returns_to_original_day():
    start = datetime(2027, 1, 31, 9)
    plan = Plan(goal="review", start=start, repeat="monthly")
    feb = next_due(plan, start.timestamp(), start.timestamp())
    assert datetime.fromtimestamp(feb) == datetime(2027, 2, 28, 9)
    assert datetime.fromtimestamp(next_due(plan, start.timestamp(), feb)) == datetime(2027, 3, 31, 9)


def test_file_watch_and_declared_read(db_session, tmp_path, monkeypatch):
    from engine.dlc import BuiltinContributionSet, ContributionCompiler, DlcPackageService
    from engine.dlc.api import DlcOperationContext
    from scripts.build_dbfox_workspace_dlc_fixture import build_dbfox_workspace_dlc_fixture

    monkeypatch.setenv("DBFOX_RUNTIME_DIR", str(tmp_path / "runtime"))
    built = build_dbfox_workspace_dlc_fixture(tmp_path / "archives")
    dlcs = DlcPackageService(tmp_path / "runtime" / "dlcs")
    dlcs.trust_publisher_from_file(
        built.archive,
        expected_package_digest=built.package_digest,
        expected_publisher_key_id=built.publisher_fingerprint,
    )
    dlcs.install_from_file(built.archive)
    dlcs.set_desired_enabled("dbfox.workspace", True)
    snapshot = ContributionCompiler(dlcs.storage_root).compile(built_ins=BuiltinContributionSet())
    create = snapshot.get_operation("dbfox.workspace", "binding.create").spec
    root = tmp_path / "work"
    root.mkdir()
    path = root / "signal.txt"
    path.write_text("first", encoding="utf8")
    create.handler(
        create.input_model(root_path=str(root)),
        DlcOperationContext("dbfox.workspace", "binding.create", project_id="ours"),
    )
    db = db_session
    import pyarrow as pa
    import pyarrow.parquet as pq
    (root / "reports").mkdir()
    report = "reports/current.parquet"
    pq.write_table(pa.table({"x": [1], "other": [9]}), root / report)
    service, key, due = setup_task(db, snapshot, files=["signal.txt"], projections={report:["x"]}, watch_files=True)
    service.tick(key, due)
    service.coordinator.wake.assert_not_called()
    db.expire_all()
    task = db.get(ContinuingTask, key)
    pq.write_table(pa.table({"x": range(21), "other": range(21)}), root / report)
    service.tick(key, task.due)
    service.coordinator.wake.assert_called_once_with("s")
    db.expire_all()
    run = db.get(AgentRun, task.run_id)
    run.status = "running"
    assert manage(db, run.id, {"action": "read", "path": "signal.txt"}, snapshot)["content"] == "first"
    read = dict(action="read", path=report)
    first = manage(db, run.id, read, snapshot)
    assert first["total"] == 21 and first["rows"][0] == {"x": 0}
    with pytest.raises(ValueError):
        manage(db, run.id, dict(read, page=2), snapshot)
    assert manage(db, run.id, dict(read, page=2, version=first["version"]), snapshot)["rows"] == [{"x":20}]
    with pytest.raises(ValueError):
        manage(db, run.id, {"action": "read", "path": "other.txt"}, snapshot)
    run.status = "failed"
    db.commit()
    service.tick(key, due + 1)
    service.tick(key, due + 2)
    db.expire_all()
    assert task.status == "blocked"
    service.coordinator.wake.assert_called_once()
    service.decide(key, task.revision, "start")
    service.tick(key, task.due + 3)
    db.expire_all()
    assert task.status == "running" and task.run_id != run.id
    run = db.get(AgentRun, task.run_id)
    assert authorized(db, run, snapshot).id == key
    delete = snapshot.get_operation("dbfox.workspace", "binding.delete").spec
    delete.handler(delete.input_model(), DlcOperationContext("dbfox.workspace", "binding.delete", project_id="ours"))
    other = tmp_path / "other"
    other.mkdir()
    create.handler(
        create.input_model(root_path=str(other)),
        DlcOperationContext("dbfox.workspace", "binding.create", project_id="ours"),
    )
    with pytest.raises(ValueError):
        authorized(db, run, snapshot)


def test_production_probe_waits_for_specific_approval(db_session, tmp_path):
    from sqlite3 import connect
    from verification.tests.system.test_dbfox_data_domain_model import _snapshot, _invoke

    db = db_session
    _, snapshot = _snapshot(tmp_path)
    path = tmp_path / "production.db"
    with connect(path) as conn:
        conn.executescript("CREATE TABLE events(id INTEGER); INSERT INTO events VALUES(1);")
    conn.close()
    database = (
        _invoke(
            snapshot,
            "profiles.create",
            "ours",
            dict(
                name="live",
                provider="sqlite",
                environment="prod",
                is_read_only=True,
                initial_database_name=str(path),
            ),
        )
        .databases[0]
        .id
    )
    _invoke(snapshot, "catalog.refresh", "ours", dict(database_id=database))
    service, key, due = setup_task(
        db, snapshot, check=dict(database=database, sql="SELECT COUNT(id) AS ready FROM events")
    )
    service.tick(key, due)
    service.coordinator.wake.assert_not_called()
    db.expire_all()
    task = db.get(ContinuingTask, key)
    assert task.status == "blocked" and "review_sql" in task.progress
    service.decide(key, task.revision, "start")
    service.tick(key, due + 1)
    service.coordinator.wake.assert_called_once_with("s")
    db.expire_all()
    run = db.get(AgentRun, task.run_id)
    run.status = "waiting_approval"
    db.commit()
    service.tick(key, due + 2)
    db.expire_all()
    assert task.notice == "等待操作审批"
    run.status = "completed"
    db.commit()
    service.tick(key, due + 3)
    db.expire_all()
    assert task.status == "scheduled" and task.notice is None
