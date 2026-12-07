"""Local HTTP boundary for durable Agent Dock state and live Workbench requests."""

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from engine.agent.dock import (
    DockMutationRequest, DockResourceTarget, DockStateProjection, WORKSPACE_FILE_KIND, WORKSPACE_ROOT_KIND,
)
from engine.agent.repositories.dock import DockSurfaceRepository
from engine.db import get_db
from engine.models import AgentSession
from engine.runtime_composition import authorize_project_resources, build_attempt_resource_resolver
from engine.workbench_presentations import WorkbenchPresentation, WorkbenchPresentationReceipt

router = APIRouter()


def _authorize_resource_target(db: Session, project_id: str, target: DockResourceTarget) -> DockResourceTarget:
    if target.object.kind != WORKSPACE_FILE_KIND or target.authority.kind != WORKSPACE_ROOT_KIND:
        raise HTTPException(status_code=422, detail={"code": "UNSUPPORTED_DOCK_RESOURCE"})

    path = target.object.id
    try:
        refs = authorize_project_resources(db, project_id, (target.authority,))
        (ref,) = refs
        if ref.version != target.object.version or target.locator not in (None, path):
            raise ValueError("Resource locator or version does not match")
        workspace = build_attempt_resource_resolver(db).resolve(refs)[ref.canonical()]
        return DockResourceTarget.workspace_file(workspace, ref, path)
    except (KeyError, ValueError, OSError) as exc:
        raise HTTPException(status_code=409, detail={"code": "DOCK_RESOURCE_UNAVAILABLE"}) from exc


@router.get(
    "/conversations/{conversation_id}/dock",
    response_model=DockStateProjection,
)
def get_conversation_dock(
    conversation_id: str,
    db: Session = Depends(get_db),
) -> DockStateProjection:
    aggregate = db.get(AgentSession, conversation_id)
    if aggregate is None or aggregate.deleted_at is not None:
        raise HTTPException(status_code=404, detail={"code": "CONVERSATION_NOT_FOUND"})
    return DockSurfaceRepository(db).get_state(conversation_id)


@router.patch(
    "/conversations/{conversation_id}/dock",
    response_model=DockStateProjection,
)
def mutate_conversation_dock(
    conversation_id: str,
    payload: DockMutationRequest,
    db: Session = Depends(get_db),
) -> DockStateProjection:
    aggregate = db.get(AgentSession, conversation_id)
    if aggregate is None or aggregate.deleted_at is not None:
        raise HTTPException(status_code=404, detail={"code": "CONVERSATION_NOT_FOUND"})
    repo = DockSurfaceRepository(db)
    surface_key = payload.surface_key
    resource_target = payload.resource_target
    resource_present = payload.action == "present" and payload.kind == "resource"
    if resource_present:
        if resource_target is None or payload.target_id is not None or payload.target_url is not None:
            raise HTTPException(status_code=422, detail={"code": "INVALID_DOCK_SURFACE"})
        resource_target = _authorize_resource_target(db, str(aggregate.project_id or ""), resource_target)
        surface_key = resource_target.surface_key()
    elif not surface_key or resource_target is not None:
        raise HTTPException(status_code=422, detail={"code": "INVALID_DOCK_SURFACE"})

    try:
        if payload.action == "focus":
            state = repo.focus_surface(conversation_id, surface_key)
        elif payload.action == "close":
            state = repo.close_surface(conversation_id, surface_key)
        elif payload.action == "pin":
            state = repo.set_pinned(conversation_id, surface_key, True)
        elif payload.action == "unpin":
            state = repo.set_pinned(conversation_id, surface_key, False)
        elif payload.action == "update_state":
            state = repo.update_state(conversation_id, surface_key, payload.state or {})
        elif payload.action == "present":
            if payload.kind is None or not payload.title:
                raise HTTPException(status_code=422, detail={"code": "INVALID_DOCK_SURFACE", "message": "kind and title are required to present a surface"})
            state, _ = repo.present_surface(
                conversation_id,
                surface_key=surface_key,
                kind=payload.kind,
                title=payload.title,
                target_id=payload.target_id,
                target_url=payload.target_url,
                resource_target=resource_target,
                state=payload.state,
                preview=payload.preview,
                focus=payload.focus,
                protect_pinned_focus=not resource_present,
            )
        else:
            raise HTTPException(status_code=422, detail={"code": "INVALID_DOCK_ACTION"})
    except KeyError as exc:
        raise HTTPException(status_code=404, detail={"code": "DOCK_SURFACE_NOT_FOUND", "message": str(exc)}) from exc
    db.commit()
    DockSurfaceRepository.notify_committed(conversation_id)
    return state


@router.post("/conversations/{conversation_id}/workbench-presentations/{invocation_id}/claim")
def claim_workbench_presentation(
    conversation_id: str, invocation_id: str, request: Request,
) -> WorkbenchPresentation | None:
    broker = getattr(request.app.state, "workbench_presentations", None)
    return broker.claim(conversation_id, invocation_id) if broker is not None else None


@router.post("/conversations/{conversation_id}/workbench-presentations/{invocation_id}/receipt", status_code=204)
def acknowledge_workbench_presentation(
    conversation_id: str, invocation_id: str, payload: WorkbenchPresentationReceipt, request: Request,
) -> Response:
    broker = getattr(request.app.state, "workbench_presentations", None)
    if broker is None or not broker.acknowledge(conversation_id, invocation_id, payload):
        raise HTTPException(status_code=404, detail={
            "code": "WORKBENCH_PRESENTATION_UNAVAILABLE",
            "message": "The Workbench presentation request is no longer available.",
        })
    return Response(status_code=204)
