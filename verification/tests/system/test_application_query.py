import pytest

from dbfox_dlc_api import DlcOperationError
from verification.tests.system.test_catalog_knowledge import Catalog
from verification.tests.system.test_dbfox_data_domain_model import _invoke


def test_authorized_application_parameters_and_refresh(tmp_path):
    catalog = Catalog(tmp_path, """
        CREATE TABLE readings(id INTEGER, label TEXT);
        INSERT INTO readings VALUES (1,'a'),(2,'b'),(3,'a');
    """, "readings")
    request = dict(database_id=catalog.db, resource_version=catalog.refs[0].version,
                   sql="SELECT id, label FROM readings WHERE label = :choice AND id >= :minimum ORDER BY id",
                   fields=["id", "label"], parameters={"choice": "a", "minimum": 2})

    def read(**patch):
        return _invoke(catalog.snapshot, "query.application", "ours", {**request, **patch})

    first = read()
    if first.review_sql:
        request["approval"] = first.fingerprint
        first = read()
    assert first.rows == [{"id": 3, "label": "a"}]
    catalog.execute("INSERT INTO readings VALUES (4,'a')")
    assert len(read().rows) == 2
    quoted = read(parameters={"choice": "a' OR 1=1 --", "minimum": 0})
    assert quoted.rows == []
    assert quoted.fingerprint != first.fingerprint
    for bad in (dict(resource_version="expired"), dict(parameters={}), dict(fields=["id"]),
                dict(sql="DELETE FROM readings"), dict(parameters={"choice":"a"})):
        with pytest.raises(DlcOperationError):
            read(**bad)
    with pytest.raises(DlcOperationError):
        _invoke(catalog.snapshot, "query.application", "other", request)


def test_source_is_one_complete_view_from_visible_history():
    from types import SimpleNamespace
    from engine.models import AgentRun, AgentMessage
    from engine.pi_host.session import current_view_source

    prefix = "📊 Report\n"
    block = '```dbfox-ui\n{}\n<p>📈</p>\n```'
    run = SimpleNamespace(session_id="s", assistant_message_id="m", status="completed", cancel_requested=False)
    msg = SimpleNamespace(session_id="s", role="assistant", status="completed", content=prefix + block + "\n" + block)
    db = {(AgentRun, "r"): run, (AgentMessage, "m"): msg}
    work = dict(kind="dbfox-ui", run_id="r", message_id="message:r:terminal",
                offset=len(prefix)+1, end=len(prefix+block)+2)
    reader = SimpleNamespace(get=lambda model, uid: db.get((model, uid)))
    assert current_view_source(reader, "s", work, {"r"}) == block
    assert current_view_source(reader, "s", work, set()) is None
    assert current_view_source(reader, "other", work, {"r"}) is None
    assert current_view_source(reader, "s", dict(work, end=len(msg.content)+3), {"r"}) is None
    run.cancel_requested = True
    assert current_view_source(reader, "s", work, {"r"}) is None


def test_production_review_pins_definition_but_not_values(tmp_path):
    from importlib import import_module
    from sqlite3 import connect
    from verification.tests.system.test_dbfox_data_domain_model import _snapshot

    _, snapshot = _snapshot(tmp_path)
    path = tmp_path / "live.sqlite"
    with connect(path) as conn:
        conn.executescript("CREATE TABLE readings(id INTEGER); INSERT INTO readings VALUES (1),(2);")
    conn.close()
    database = _invoke(snapshot, "profiles.create", "ours", {
        "name": "review", "provider": "sqlite", "is_read_only": True,
        "environment": "prod", "initial_database_name": str(path),
    }).databases[0].id
    ref = next(item for item in snapshot.resource_providers[0](None,"ours") if item.id == database)
    _invoke(snapshot, "catalog.refresh", "ours", {"database_id": database})
    request = dict(database_id=database, resource_version=ref.version,
                   sql="SELECT id FROM readings WHERE id = :n", fields=["id"], parameters={"n":1})
    def query(**changes):
        return _invoke(snapshot, "query.application", "ours", {**request, **changes})
    review = query()
    assert review.review_sql and review.rows is None
    request["approval"] = review.fingerprint
    assert query(parameters={"n":2}).rows == [{"id":2}]
    changed = query(sql="SELECT id FROM readings WHERE id > :n")
    assert changed.review_sql and changed.fingerprint != review.fingerprint and changed.rows is None

    spec = snapshot.get_operation("dbfox.data", "query.application").spec
    module = import_module(spec.handler.__module__)
    renderer = import_module(module.__package__ + ".sql.bound_parameters")
    for dialect in ("postgresql", "mysql"):
        query_spec = spec.input_model.model_validate({
            **request, "sql":"SELECT id FROM readings WHERE id = :n AND label LIKE 'x%'"
        })
        statement, values = renderer.bind_values(query_spec.sql, query_spec.parameters, dialect)
        sql, args = renderer.render_dbapi_sql(statement, dialect, values)
        assert "%(dbfox_p0)s" in sql and "x%%" in sql and args == {"dbfox_p0":1}
