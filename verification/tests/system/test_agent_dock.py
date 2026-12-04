"""Tests for durable Agent Dock surfaces, focus arbitration, events, tools, and API handlers."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session

from engine.agent.dock import DockMutationRequest
from engine.agent.events import RuntimeEventType
from engine.agent.projection import conversation_snapshot
from engine.agent.repositories.dock import DockSurfaceRepository
from engine.agent.repositories.events import EventRepository
from engine.api.workbench import get_conversation_dock, mutate_conversation_dock
from engine.errors import ToolInputError
from engine.models import AgentSession, Project
from engine.tools.builtin.workbench import DockCloseTool, DockFocusTool, DockPresentInput, DockFocusInput, DockCloseInput, DockPresentTool
from engine.tools.runtime import ToolRunContext


def _create_session(db: Session, session_id: str) -> None:
    if db.get(Project, "p-dock") is None:
        db.add(Project(id="p-dock", name="Dock Project"))
        db.flush()
    db.add(
        AgentSession(
            id=session_id,
            project_id="p-dock",
            title="Dock Test Session",
        )
    )
    db.commit()


def test_dock_preview_reuse_and_pinned_focus_protection(db_session: Session) -> None:
    _create_session(db_session, "dock-sess-1")
    repo = DockSurfaceRepository(db_session)
    state, focused = repo.present_surface(
        "dock-sess-1",
        surface_key="artifact:a1",
        kind="artifact",
        title="Preview 1",
        target_id="a1",
        preview=True,
        focus=True,
    )
    assert focused is True
    assert state.active_surface_key == "artifact:a1"
    assert len(state.surfaces) == 1

    # Second unpinned preview of the same kind replaces the preview slot.
    state, focused = repo.present_surface(
        "dock-sess-1",
        surface_key="artifact:a2",
        kind="artifact",
        title="Preview 2",
        target_id="a2",
        preview=True,
        focus=True,
    )
    assert focused is True
    assert state.active_surface_key == "artifact:a2"
    assert [s.surface_key for s in state.surfaces] == ["artifact:a2"]

    # Pinning promotes preview -> durable and protects focus from background updates.
    state = repo.set_pinned("dock-sess-1", "artifact:a2", True)
    assert state.surfaces[0].is_pinned is True
    assert state.surfaces[0].is_preview is False

    state, focused = repo.present_surface(
        "dock-sess-1",
        surface_key="execution:job-1",
        kind="execution",
        title="Build Log",
        target_id="job-1",
        preview=False,
        focus=True,
    )
    assert focused is False
    assert state.active_surface_key == "artifact:a2"
    assert [s.surface_key for s in state.surfaces] == ["artifact:a2", "execution:job-1"]
    db_session.commit()

    events = EventRepository(db_session).list("dock-sess-1")
    assert events[-1].event_type == RuntimeEventType.DOCK_UPDATED
    assert events[-1].payload.dock is not None
    assert events[-1].payload.dock.active_surface_key == "artifact:a2"

    snapshot = conversation_snapshot(db_session, "dock-sess-1")
    assert snapshot is not None
    assert snapshot["dock"]["active_surface_key"] == "artifact:a2"
    assert len(snapshot["dock"]["surfaces"]) == 2


def test_dock_api_handlers_lifecycle(db_session: Session) -> None:
    _create_session(db_session, "dock-sess-2")

    state = mutate_conversation_dock(
        "dock-sess-2",
        DockMutationRequest(
            action="present",
            surface_key="artifacts:main",
            kind="artifacts",
            title="成果",
            focus=True,
        ),
        db=db_session,
    )
    assert state.active_surface_key == "artifacts:main"

    state = mutate_conversation_dock(
        "dock-sess-2",
        DockMutationRequest(
            action="update_state",
            surface_key="artifacts:main",
            state={"filter": "sql"},
        ),
        db=db_session,
    )
    assert state.surfaces[0].state == {"filter": "sql"}

    fetched = get_conversation_dock("dock-sess-2", db=db_session)
    assert len(fetched.surfaces) == 1

    state = mutate_conversation_dock(
        "dock-sess-2",
        DockMutationRequest(action="close", surface_key="artifacts:main"),
        db=db_session,
    )
    assert state.active_surface_key is None
    assert state.surfaces == []

    with pytest.raises(HTTPException) as exc_info:
        mutate_conversation_dock(
            "dock-sess-2",
            DockMutationRequest(action="focus", surface_key="missing"),
            db=db_session,
        )
    assert exc_info.value.status_code == 404


def test_dock_tools_lifecycle(db_session: Session) -> None:
    _create_session(db_session, "dock-sess-3")
    ctx = ToolRunContext(
        thread_id="dock-sess-3",
        tool_name="dock_present",
        invocation_id="inv-1",
        idempotency_key="idem-1",
        request=SimpleNamespace(session_id="dock-sess-3", run_id=None, turn_id=None),
        metadata_session=db_session,
    )

    out = DockPresentTool().run(
        DockPresentInput(kind="execution", surface_key="execution:1", title="Run Output"),
        ctx,
    )
    assert out.surface_key == "execution:1"
    assert out.focused is True

    focus_out = DockFocusTool().run(DockFocusInput(surface_key="execution:1"), ctx)
    assert focus_out.surface_key == "execution:1"

    close_out = DockCloseTool().run(DockCloseInput(surface_key="execution:1"), ctx)
    assert close_out.surface_key == "execution:1"

    with pytest.raises(ToolInputError):
        DockFocusTool().run(DockFocusInput(surface_key="missing"), ctx)
