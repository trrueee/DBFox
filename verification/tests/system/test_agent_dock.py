"""Tests for durable Agent Dock surfaces, focus arbitration, events, tools, and API handlers."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from engine.agent.dock import DockMutationRequest, DockResourceTarget, DockStateProjection
from engine.agent.events import RuntimeEventType
from engine.agent.projection import conversation_snapshot
from engine.agent.repositories.artifact import ArtifactRepository
from engine.agent.repositories.dock import DockSurfaceRepository
from engine.agent.repositories.events import EventRepository
from engine.agent.repositories.session import SessionRepository
from engine.agent.resource_refs import RequestedResourceRef, load_resource_refs
from engine.api.workbench import get_conversation_dock, mutate_conversation_dock
from engine.dlc.api import DlcOperationContext, DlcOperationError
from engine.errors import ToolInputError
from engine.models import AgentRun, AgentSession, AgentToolInvocation, Project
from engine.runtime_composition import (
    active_runtime_snapshot, authorize_project_resources, build_attempt_resource_resolver, build_product_harness,
    initialize_runtime_snapshot,
)
from engine.tools.builtin.workbench import (
    DockCloseInput, DockCloseTool, DockFocusInput, DockFocusTool, DockPresentInput, DockPresentTool,
    OpenProjectFileInput, OpenProjectFileTool,
)
from engine.tools.materialization import materialize_tools
from engine.tools.runtime import ToolRunContext
from engine.workbench_presentations import WorkbenchPresentationBroker
from verification.testkit.scripted_provider import answer_events, tool_call_events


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


def test_project_file_dock_restores_exact_resource(
    client: TestClient, db_session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("engine.runtime_composition._ACTIVE_RUNTIME_SNAPSHOT", active_runtime_snapshot())
    monkeypatch.setattr("engine.api.dlc_operations.SessionLocal", sessionmaker(bind=db_session.get_bind()))
    snapshot = initialize_runtime_snapshot(tmp_path / "dlcs", builtin_modules=True)
    _create_session(db_session, "file-dock")
    db_session.add(Project(id="other-project", name="Other Project"))
    db_session.flush()
    db_session.add(AgentSession(id="other-dock", project_id="other-project", title="Other Dock"))
    db_session.commit()

    def workspace_operation(name: str, **values):
        operation = snapshot.get_operation("dbfox.workspace", name)
        assert operation is not None
        spec = operation.spec
        context = DlcOperationContext(dlc_id="dbfox.workspace", operation_name=name, project_id="p-dock")
        return spec.handler(spec.input_model.model_validate(values), context)

    root = tmp_path / "workspace"
    root.mkdir()
    (root / "README.md").write_text("original", encoding="utf-8")
    (root / "notes.txt").write_text("notes", encoding="utf-8")
    binding = workspace_operation("binding.create", root_path=str(root))
    target = DockResourceTarget.model_validate({
        "authority": {"kind": "dbfox.workspace.root", "id": binding.id},
        "object": {"kind": "dbfox.workspace.file", "id": "README.md", "version": binding.binding_generation},
        "locator": "README.md",
    })
    request = DockMutationRequest(action="present", kind="resource", title="README.md", preview=True, resource_target=target)
    dock_url = "/api/v1/conversations/file-dock/dock"
    response = client.patch(dock_url, json=request.model_dump(mode="json", exclude_none=True))
    assert response.status_code == 200
    opened = DockStateProjection.model_validate(response.json())
    assert opened.active_surface_key == opened.surfaces[0].surface_key
    assert opened.surfaces[0].resource_target == target
    assert opened.surfaces[0].is_preview
    original = workspace_operation("files.read", path="README.md", binding_generation=binding.binding_generation)
    assert original.content == "original"
    write_url = "/api/v1/dlcs/dbfox.workspace/operations/files.write?project_id=p-dock"
    edit_request = {
        "path": "README.md", "binding_generation": binding.binding_generation,
        "expected_sha256": original.sha256, "content": "edited\r\n内容😀\r\n",
    }
    saved = client.post(write_url, json=edit_request)
    assert saved.status_code == 200, saved.text
    assert saved.json()["sha256"] != original.sha256 and saved.json()["created"] is False
    assert (root / "README.md").read_bytes() == edit_request["content"].encode("utf-8")
    after_external_edit = b"External editor saved this"
    (root / "README.md").write_bytes(after_external_edit)
    conflict = client.post(write_url, json=dict(edit_request, expected_sha256=saved.json()["sha256"]))
    assert conflict.status_code == 409 and conflict.json()["code"] == "WORKSPACE_CONFLICT"
    assert (root / "README.md").read_bytes() == after_external_edit

    assert client.get(dock_url).json() == opened.model_dump(mode="json")
    event = EventRepository(db_session).list("file-dock")[-1]
    assert event.sequence == opened.cursor
    assert event.payload.dock == opened
    assert conversation_snapshot(db_session, "file-dock")["dock"] == opened.model_dump(mode="json")

    pin = DockMutationRequest(action="pin", surface_key=opened.active_surface_key)
    cached_session = db_session.get(AgentSession, "file-dock")
    assert cached_session is not None
    with Session(db_session.get_bind()) as concurrent_writer:
        pinned = mutate_conversation_dock("file-dock", pin, db=concurrent_writer)
    assert cached_session.event_sequence < pinned.cursor
    assert pinned.surfaces[0].is_pinned and not pinned.surfaces[0].is_preview
    notes = target.model_copy(update={"object": target.object.model_copy(update={"id": "notes.txt"}), "locator": None})
    another = mutate_conversation_dock("file-dock", request.model_copy(update={"resource_target": notes}), db=db_session)
    assert another.cursor > pinned.cursor
    assert another.active_surface_key == another.surfaces[-1].surface_key
    assert len(another.surfaces) == 2
    reopened = mutate_conversation_dock("file-dock", request, db=db_session)
    assert reopened.active_surface_key == opened.active_surface_key
    assert len(reopened.surfaces) == 2

    with pytest.raises(HTTPException) as wrong_project:
        mutate_conversation_dock("other-dock", request, db=db_session)
    assert wrong_project.value.detail == {"code": "DOCK_RESOURCE_UNAVAILABLE"}
    assert not get_conversation_dock("other-dock", db=db_session).surfaces
    for path in ("../outside.txt", "D:/outside.txt"):
        invalid = target.model_copy(update={"object": target.object.model_copy(update={"id": path}), "locator": path})
        with pytest.raises(HTTPException) as unbound_path:
            mutate_conversation_dock("file-dock", request.model_copy(update={"resource_target": invalid}), db=db_session)
        assert unbound_path.value.detail == {"code": "DOCK_RESOURCE_UNAVAILABLE"}

    workspace_operation("binding.delete")
    replacement = tmp_path / "replacement"
    replacement.mkdir()
    (replacement / "README.md").write_text("original", encoding="utf-8")
    workspace_operation("binding.create", root_path=str(replacement))
    assert get_conversation_dock("file-dock", db=db_session).surfaces[0].resource_target == target
    with pytest.raises(HTTPException) as stale:
        mutate_conversation_dock("file-dock", request, db=db_session)
    assert stale.value.detail == {"code": "DOCK_RESOURCE_UNAVAILABLE"}
    with pytest.raises(DlcOperationError) as unreadable:
        workspace_operation("files.read", path="README.md", binding_generation=binding.binding_generation)
    assert unreadable.value.code == "WORKSPACE_BINDING_CHANGED"
    revoked = client.post(write_url, json=edit_request)
    assert revoked.status_code == 409 and revoked.json()["code"] == "WORKSPACE_BINDING_CHANGED"
    assert (replacement / "README.md").read_text(encoding="utf-8") == "original"

    for surface in reopened.surfaces:
        mutate_conversation_dock("file-dock", DockMutationRequest(action="close", surface_key=surface.surface_key), db=db_session)
    assert get_conversation_dock("file-dock", db=db_session).surfaces == []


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


def test_agent_presents_project_file_through_product_run_loop(
    db_session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("engine.runtime_composition._ACTIVE_RUNTIME_SNAPSHOT", active_runtime_snapshot())
    snapshot = initialize_runtime_snapshot(tmp_path / "dlcs", builtin_modules=True)
    _create_session(db_session, "agent-file-dock")
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "notes.md").write_text("notes", encoding="utf-8")
    (tmp_path / "outside.md").write_text("outside", encoding="utf-8")
    create_binding = snapshot.get_operation("dbfox.workspace", "binding.create")
    assert create_binding is not None
    binding = create_binding.spec.handler(
        create_binding.spec.input_model.model_validate({"root_path": str(root)}),
        DlcOperationContext(dlc_id="dbfox.workspace", operation_name="binding.create", project_id="p-dock"),
    )
    repo = DockSurfaceRepository(db_session)
    repo.present_surface("agent-file-dock", surface_key="artifacts:main", title="工件", kind="artifacts")
    repo.set_pinned("agent-file-dock", "artifacts:main", True)
    tool_name = "workbench_open_project_file"
    sessions = SessionRepository(db_session)
    scopes = authorize_project_resources(db_session, "p-dock", (
        RequestedResourceRef(kind="dbfox.workspace.root", id=binding.id),
    ), snapshot)
    admission = sessions.admit(
        session_id="agent-file-dock", resource_refs=scopes,
        content="请打开项目中的 notes.md。", idempotency_key="open-project-file", llm_credential_id="scripted",
        api_base=None, model_name="scripted", request_payload={},
    )
    lease = sessions.claim(session_id="agent-file-dock", owner="dock-test", ttl_seconds=60)
    assert lease is not None
    sessions.promote_next_input(lease=lease)
    db_session.commit()

    class Provider:
        sent = False

        def stream(self, *, tools, **_kwargs):
            if self.sent:
                yield from answer_events("工作台已添加项目文件页签。")
                return
            assert tool_name in {tool["name"] for tool in tools}
            self.sent = True
            yield from tool_call_events(call_id="open", tool_name=tool_name, arguments={"path": "notes.md"})

    loop = build_product_harness(
        session_factory=sessionmaker(bind=db_session.get_bind()), snapshot=snapshot,
        workbench_presentations=WorkbenchPresentationBroker(),
    )
    provider = Provider()
    from verification.testkit.pi_provider import pi_provider
    try:
        with pi_provider(provider):
            without_workspace = materialize_tools(loop.registry, execution_mode="agent_autonomous_read", available_resource_kinds=set())
            assert tool_name not in {tool.name for tool in without_workspace.tools}
            loop.execute(lease=lease, run_id=admission.run_id)
    finally:
        loop.close()

    db_session.expire_all()
    run = db_session.get(AgentRun, admission.run_id)
    assert run is not None and run.status == "completed", run.result_json if run else None
    invocation = db_session.scalars(select(AgentToolInvocation).where(AgentToolInvocation.run_id == run.id)).one()
    assert invocation.tool_name == tool_name and invocation.status == "succeeded"
    assert load_resource_refs(invocation.resource_refs_json) == scopes
    assert ArtifactRepository(db_session).list_for_run(run.id) == []
    dock = repo.get_state("agent-file-dock")
    assert dock.active_surface_key == "artifacts:main"
    file = dock.surfaces[-1]
    assert file.is_preview and file.resource_target is not None and file.resource_target.locator == "notes.md"
    updated = [
        event for event in EventRepository(db_session).list("agent-file-dock")
        if event.run_id == run.id and event.event_type == RuntimeEventType.DOCK_UPDATED
    ]
    assert len(updated) == 1 and updated[0].payload.dock is not None
    assert updated[0].payload.dock.surfaces[-1].surface_key == file.surface_key
    with pytest.raises(ToolInputError, match=tool_name):
        DockFocusTool().run(DockFocusInput(surface_key=file.surface_key), ToolRunContext(idempotency_key="focus"))

    context = ToolRunContext(
        request=SimpleNamespace(session_id="agent-file-dock"), idempotency_key="invalid-project-file",
        metadata_session=db_session, scope_refs=scopes,
        resolved_resources=build_attempt_resource_resolver(snapshot=snapshot).resolve(scopes),
    )
    for path in ("../outside.md", "missing.md", "."):
        with pytest.raises(ToolInputError, match="authorized project folder"):
            OpenProjectFileTool().run(OpenProjectFileInput(path=path), context)
    with pytest.raises(ToolInputError, match="no authorized Workspace folder"):
        OpenProjectFileTool().run(OpenProjectFileInput(path="notes.md"), context.model_copy(update={"scope_refs": ()}))
    assert repo.get_state("agent-file-dock") == dock

    user_dock = mutate_conversation_dock("agent-file-dock", DockMutationRequest(
        action="present", kind="resource", resource_target=file.resource_target, title="notes.md", preview=True,
    ), db=db_session)
    assert user_dock.active_surface_key == file.surface_key
    assert len(user_dock.surfaces) == 2
