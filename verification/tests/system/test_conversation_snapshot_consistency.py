"""Exercise HTTP projections across a writer commit without modifying the API."""

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from engine.agent.repositories.session import SessionRepository


@pytest.mark.parametrize("suffix", ["", "/history"])
def test_conversation_cursor_and_runs_share_a_read_snapshot(client, db_session, suffix):
    session_id = str(SessionRepository(db_session).create(project_id=None, title="QA").id)
    db_session.commit()
    engine = db_session.get_bind()
    url = f"/api/v1/conversations/{session_id}{suffix}"
    first = client.get(url)
    assert first.status_code == 200
    baseline = first.json()
    assert not baseline["runs"]
    db_session.expire_all()
    committed = []

    def commit_between_reads(conn, cursor, statement, parameters, context, executemany):
        if committed or "FROM agent_runs" not in statement:
            return
        committed.append("started")
        # A separate WAL writer commits after AgentSession was read, just
        # before the reader's run query. No sleeps, clock or cursor mutation.
        with Session(engine) as writer:
            admitted = SessionRepository(writer).admit(
                session_id=session_id, resource_refs=(), content="new input",
                idempotency_key="test", llm_credential_id="fixture", api_base=None,
                model_name=None, request_payload={},
            )
            writer.commit()
            committed.append(admitted.run_id)

    event.listen(engine, "before_cursor_execute", commit_between_reads)
    try:
        during = client.get(url)
    finally:
        event.remove(engine, "before_cursor_execute", commit_between_reads)
    assert during.status_code == 200 and len(committed) == 2
    db_session.expire_all()
    latest = client.get(url).json()
    assert latest["cursor"] > baseline["cursor"]
    assert [row["id"] for row in latest["runs"]] == [committed[1]]
    current = during.json()
    assert (current["cursor"], len(current["runs"])) == (baseline["cursor"], 0)
    assert current["items"] == baseline["items"]

def test_projection_does_not_leave_an_idle_sqlite_read_lock(db_session):
    from engine.agent.projection import conversation_snapshot

    session_id = str(SessionRepository(db_session).create(project_id=None, title="QA").id)
    db_session.commit()
    raw = db_session.connection().connection.driver_connection
    before = raw.in_transaction
    assert conversation_snapshot(db_session, session_id)["cursor"] == 0
    assert raw.in_transaction == before
    assert conversation_snapshot(db_session, "missing") is None
    assert raw.in_transaction == before


def test_projection_does_not_commit_or_rollback_existing_writer(db_session):
    from engine.agent.projection import conversation_snapshot
    from engine.models import AgentSession

    session_id = str(SessionRepository(db_session).create(project_id=None, title="pending").id)
    raw = db_session.connection().connection.driver_connection
    assert raw.in_transaction
    assert conversation_snapshot(db_session, session_id)["session"]["title"] == "pending"
    assert raw.in_transaction
    db_session.rollback()
    assert db_session.get(AgentSession, session_id) is None
