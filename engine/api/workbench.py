"""Local HTTP boundary for durable Agent Dock state and live Workbench requests."""

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from engine.agent.dock import DockMutationRequest, DockStateProjection
from engine.agent.repositories.dock import DockSurfaceRepository
from engine.db import get_db
from engine.models import AgentSession
from engine.workbench_presentations import WorkbenchPresentation, WorkbenchPresentationReceipt

router = APIRouter()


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
    try:
        if payload.action == "focus":
            state = repo.focus_surface(conversation_id, payload.surface_key)
        elif payload.action == "close":
            state = repo.close_surface(conversation_id, payload.surface_key)
        elif payload.action == "pin":
            state = repo.set_pinned(conversation_id, payload.surface_key, True)
        elif payload.action == "unpin":
            state = repo.set_pinned(conversation_id, payload.surface_key, False)
        elif payload.action == "update_state":
            state = repo.update_state(conversation_id, payload.surface_key, payload.state or {})
        elif payload.action == "present":
            if payload.kind is None or not payload.title:
                raise HTTPException(status_code=422, detail={"code": "INVALID_DOCK_SURFACE", "message": "kind and title are required to present a surface"})
            state, _ = repo.present_surface(
                conversation_id,
                surface_key=payload.surface_key,
                kind=payload.kind,
                title=payload.title,
                target_id=payload.target_id,
                target_url=payload.target_url,
                state=payload.state,
                preview=payload.preview,
                focus=payload.focus,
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
