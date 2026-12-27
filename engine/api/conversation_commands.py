from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session
from sqlalchemy.exc import NoResultFound
from sqlalchemy import select

from engine.agent.approval import Approval, ApprovalConflict
from engine.agent.references import ConversationInputReference
from engine.agent.projection import conversation_snapshot
from engine.agent.question import (
    QuestionAnswer,
    QuestionConflict,
    QuestionRequest,
    QuestionStatus,
)
from engine.agent.repositories.approval import ApprovalRepository
from engine.agent.repositories.question import QuestionRepository
from engine.agent.repositories.resource_intent import ConversationResourceIntentRepository
from engine.agent.repositories.run import RunRepository
from engine.agent.repositories.session import SessionRepository
from engine.agent.repositories.tool import ToolInvocationRepository
from engine.agent.resource_refs import RequestedResourceRef
from engine.agent.run_item import project_run
from engine.app.safe_errors import FixedErrorCode, fixed_error_detail
from engine.api.conversation_common import coordinator
from engine.api.conversation_contracts import (
    ApprovalResolutionRequest,
    ArtifactSelectionRequest,
    ConversationCreateRequest,
    ConversationInputRequest,
    ConversationPatchRequest,
    QuestionResolutionRequest,
)
from engine.db import get_db
from engine.errors import DBFoxError
from engine.json_codec import loads as json_loads
from engine.llm.config import LlmConfigurationError, normalize_product_llm_preferences
from engine.llm.local_model import ManagedLocalModel
from engine.models import AgentApproval, AgentQuestionRequest, AgentRun, AgentRunItemRecord, AgentSession, Project, ConversationAttachment, SessionResourceRetirement
from engine.runtime_composition import authorize_project_resources
from engine.runtime_composition import authorize_conversation_resources
from engine.runtime_composition import deliver_session_resource_retirements
from engine.runtime_composition import get_active_runtime_snapshot
from engine.agent.repositories.write_transaction import begin_agent_write
from engine.json_codec import dumps as json_dumps
from engine.attachments import ATTACHMENT_RESOURCE_KIND, AttachmentService, AttachmentError
from engine.schemas.api_responses import (
    ArtifactSelectionResponse,
    ConversationDeleteResponse,
    ConversationInputAcceptedResponse,
    ConversationSnapshotResponse,
    RunCancelledResponse,
)


router = APIRouter()


def _requested_resource_identity(kind: str, resource_id: str) -> RequestedResourceRef:
    return RequestedResourceRef(kind=kind, id=resource_id)


def _merge_requested_resource_identities(
    intent_refs: tuple[RequestedResourceRef, ...],
    message_refs: tuple[RequestedResourceRef, ...],
) -> tuple[RequestedResourceRef, ...]:
    merged: list[RequestedResourceRef] = []
    seen: set[tuple[str, str]] = set()
    for ref in (*intent_refs, *message_refs):
        key = (ref.kind, ref.id)
        if key in seen:
            continue
        seen.add(key)
        merged.append(ref)
    return tuple(merged)


def _reference_resource_identities(
    references: tuple[ConversationInputReference, ...],
) -> tuple[RequestedResourceRef, ...]:
    """Derive requested authority from typed references at the server boundary."""

    return tuple(
        reference.authority
        for reference in references
        if reference.authority is not None
    )


@router.post("/conversations", response_model=ConversationSnapshotResponse)
def create_conversation(
    payload: ConversationCreateRequest,
    db: Session = Depends(get_db),
) -> dict[str, object]:
    project = db.get(Project, payload.project_id)
    if project is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "PROJECT_NOT_FOUND", "message": "Project not found."},
        )
    requested_intents = list(payload.resource_intents)
    try:
        authorized_intents = authorize_project_resources(
            db,
            project_id=payload.project_id,
            requested=requested_intents,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": "INVALID_RESOURCE_INTENT", "message": str(exc)},
        ) from exc

    row = SessionRepository(db).create(
        project_id=payload.project_id,
        title=payload.title or "New conversation",
    )
    if authorized_intents:
        ConversationResourceIntentRepository(db).replace(
            str(row.id),
            tuple(
                _requested_resource_identity(ref.kind, ref.id)
                for ref in authorized_intents
            ),
        )
    db.commit()
    detail = conversation_snapshot(db, str(row.id))
    if detail is None:
        raise RuntimeError("Committed conversation projection is missing")
    return detail


@router.patch(
    "/conversations/{conversation_id}",
    response_model=ConversationSnapshotResponse,
)
def patch_conversation(
    conversation_id: str,
    payload: ConversationPatchRequest,
    db: Session = Depends(get_db),
) -> dict[str, object]:
    row = SessionRepository(db).update_metadata(
        session_id=conversation_id,
        title=payload.title,
        archived=payload.archived,
    )
    if row is None:
        raise DBFoxError("Conversation not found.", code="CONVERSATION_NOT_FOUND")
    if payload.resource_intents is not None:
        try:
            authorized_intents = authorize_project_resources(
                db,
                project_id=str(row.project_id or ""),
                requested=payload.resource_intents,
            )
            ConversationResourceIntentRepository(db).replace(
                conversation_id,
                tuple(
                    _requested_resource_identity(ref.kind, ref.id)
                    for ref in authorized_intents
                ),
            )
        except ValueError as exc:
            db.rollback()
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_RESOURCE_INTENT", "message": str(exc)},
            ) from exc
    db.commit()
    detail = conversation_snapshot(db, conversation_id)
    if detail is None:
        raise RuntimeError("Committed conversation projection is missing")
    return detail


@router.delete(
    "/conversations/{conversation_id}",
    response_model=ConversationDeleteResponse,
)
def delete_conversation(
    conversation_id: str,
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    begin_agent_write(db)
    if db.get(SessionResourceRetirement, conversation_id) is None:
        ids = list(db.scalars(select(ConversationAttachment.id).where(ConversationAttachment.session_id == conversation_id)))
        db.add(SessionResourceRetirement(session_id=conversation_id, attachment_ids_json=json_dumps(ids)))
    deletion = SessionRepository(db).request_delete(session_id=conversation_id)
    active_coordinator = coordinator(request) if deletion.status == "deleting" else None
    db.commit()
    if deletion.running_invocations and active_coordinator is not None:
        active_coordinator.cancel_invocations(deletion.running_invocations)
    if active_coordinator is not None:
        active_coordinator.wake(conversation_id)
    deliver_session_resource_retirements(db)
    return {"status": deletion.status}


@router.post(
    "/conversations/{conversation_id}/inputs",
    response_model=ConversationInputAcceptedResponse,
    status_code=202,
)
def admit_conversation_input(
    conversation_id: str,
    payload: ConversationInputRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, object]:
    active_coordinator = coordinator(request)
    aggregate = db.get(AgentSession, conversation_id)
    if aggregate is None or aggregate.deleted_at is not None:
        raise HTTPException(
            status_code=404,
            detail={"code": "CONVERSATION_NOT_FOUND", "message": "Conversation not found."},
        )

    if any(ref.object and ref.object.kind == ATTACHMENT_RESOURCE_KIND for ref in payload.references):
        if not any(
            requirement.kind == ATTACHMENT_RESOURCE_KIND
            for contribution in get_active_runtime_snapshot().tools
            for requirement in contribution.tool.execution.required_resources
        ):
            raise HTTPException(status_code=409, detail={
                "code": "ATTACHMENT_PROCESSOR_UNAVAILABLE",
                "message": "文件处理扩展未启用，请启用相应扩展后重试。",
            })

    try:
        intent_refs = ConversationResourceIntentRepository(db).list(conversation_id)
        requested_identities = _merge_requested_resource_identities(
            intent_refs,
            _merge_requested_resource_identities(
                tuple(payload.requested_resources or ()),
                _merge_requested_resource_identities(
                    _reference_resource_identities(tuple(payload.references)),
                    tuple(RequestedResourceRef(kind=r.object.kind, id=r.object.id) for r in payload.references
                          if r.object is not None and r.object.kind == ATTACHMENT_RESOURCE_KIND),
                ),
            ),
        )
        attachment_objects = {r.object.id for r in payload.references if r.object and r.object.kind == ATTACHMENT_RESOURCE_KIND}
        if any(r.kind == ATTACHMENT_RESOURCE_KIND and r.id not in attachment_objects for r in requested_identities):
            raise ValueError("An attachment must be included as an explicit message reference")
        resource_refs = authorize_conversation_resources(db, conversation_id, list(requested_identities))
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": "INVALID_RESOURCE_REQUEST", "message": str(exc)},
        ) from exc

    if payload.branch_from_run_id or payload.thinking_level:
        if payload.delivery_mode.value not in ("queue", "cancel_and_replace"):
            raise HTTPException(400, detail={"code": "INVALID_INPUT", "message": "请在新请求中选择分支和思考强度。"})
    if payload.branch_from_run_id:
        from engine.pi_host.session import recovery_turn

        source = db.get(AgentRun, payload.branch_from_run_id)
        if not source or source.session_id != conversation_id or not (
            source.status == "completed" or recovery_turn(source)
        ):
            raise HTTPException(400, detail={"code": "INVALID_INPUT", "message": "请选择当前会话中已完成的请求或可继续的工作。"})

    local_model: ManagedLocalModel | None = getattr(request.app.state, "local_model", None)
    try:
        llm_payload: dict[str, object] = {"content": payload.content, "delivery_mode": payload.delivery_mode.value}
        if payload.branch_from_run_id:
            llm_payload["branch_from_run_id"] = payload.branch_from_run_id
        if payload.thinking_level:
            llm_payload["thinking_level"] = payload.thinking_level
        if payload.answer_requirements is not None:
            llm_payload["answer_requirements"] = payload.answer_requirements.model_dump(mode="json")
        if payload.pi_provider:
            from engine.pi_host.auth import native_model
            if payload.api_base or payload.provider or not payload.model_name or not payload.llm_credential_id:
                raise ValueError("Invalid Pi selection")
            native_model(payload.pi_provider, payload.model_name, payload.llm_credential_id)
            credential_id = payload.llm_credential_id
            api_base = None
            model_name = payload.model_name
            llm_payload["pi_provider"] = payload.pi_provider
        elif local_model is not None and local_model.configured:
            profile = local_model.require_profile()
            credential_id = None
            api_base = None
            model_name = profile.model_name
            llm_payload["model_digest"] = profile.model_digest
        else:
            preferences = normalize_product_llm_preferences(
                llm_credential_id=payload.llm_credential_id,
                api_base=payload.api_base,
                model_name=payload.model_name,
            )
            credential_id = payload.llm_credential_id
            api_base = preferences.api_base
            model_name = preferences.model_name
            if payload.provider is not None:
                llm_payload["provider"] = payload.provider
        admission = SessionRepository(db).admit(
            session_id=conversation_id,
            resource_refs=tuple(resource_refs),
            references=tuple(payload.references),
            content=payload.content,
            idempotency_key=payload.idempotency_key,
            llm_credential_id=credential_id,
            api_base=api_base,
            model_name=model_name,
            request_payload=llm_payload,
            delivery_mode=payload.delivery_mode,
            selected_artifact_ids=payload.selected_artifact_ids,
            workspace_context=payload.workspace_context,
        )
        AttachmentService(db).admit(conversation_id, admission.input_id, tuple(payload.references))
        db.commit()
        run = db.get(AgentRun, admission.run_id)
        user_item = db.get(AgentRunItemRecord, admission.user_message_id)
        aggregate = db.get(AgentSession, conversation_id)
        if run is None or user_item is None or aggregate is None:
            raise RuntimeError("Committed Agent admission projection is incomplete")
        admission_projection = {
            "protocol_version": 2,
            "cursor": int(aggregate.event_sequence or 0),
            "items": [json_loads(str(user_item.item_json))],
            "runs": [project_run(run)],
        }
    except AttachmentError as exc:
        db.rollback()
        raise HTTPException(exc.status, detail={"code": exc.code, "message": str(exc)}) from None
    except LlmConfigurationError as exc:
        db.rollback()
        raise HTTPException(
            status_code=503 if local_model is not None and local_model.configured else 400,
            detail=fixed_error_detail(exc.code),
        ) from None
    except ValueError:
        db.rollback()
        raise HTTPException(
            status_code=400,
            detail=fixed_error_detail(FixedErrorCode.AGENT_INPUT_INVALID),
        ) from None
    active_coordinator.wake(conversation_id)
    return {
        "session_id": conversation_id,
        "input_id": admission.input_id,
        "run_id": admission.run_id,
        "user_message_id": admission.user_message_id,
        "input_sequence": admission.input_sequence,
        "event_cursor": admission_projection["cursor"],
        "projection": admission_projection,
        "stream_path": f"/conversations/{conversation_id}/stream",
    }


@router.post(
    "/conversations/{conversation_id}/artifact-selection",
    response_model=ArtifactSelectionResponse,
)
def select_conversation_artifact(
    conversation_id: str,
    payload: ArtifactSelectionRequest,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    try:
        SessionRepository(db).select_artifact(
            session_id=conversation_id,
            artifact_id=payload.artifact_id,
            selected_by="user",
        )
        db.commit()
    except ValueError:
        db.rollback()
        raise HTTPException(status_code=404, detail={"code": "ARTIFACT_NOT_FOUND"}) from None
    return {"session_id": conversation_id, "artifact_id": payload.artifact_id}


@router.post(
    "/conversations/{conversation_id}/approvals/{approval_id}/resolve",
    response_model=Approval,
)
def resolve_approval(
    conversation_id: str,
    approval_id: str,
    payload: ApprovalResolutionRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, object]:
    row = db.get(AgentApproval, approval_id)
    if row is None or str(row.session_id) != conversation_id:
        raise HTTPException(status_code=404, detail={"code": "APPROVAL_NOT_FOUND"})
    active_coordinator = coordinator(request)
    try:
        value = ApprovalRepository(db).resolve(
            approval_id=approval_id,
            expected_version=payload.expected_version,
            approved=payload.decision == "approve",
            actor="user",
            note=payload.note,
        )
        db.commit()
    except ApprovalConflict:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail={"code": "APPROVAL_CONFLICT", "message": "批准状态已变化，请刷新后重试。"},
        ) from None
    active_coordinator.wake(value.session_id)
    return value.model_dump(mode="json")


@router.post(
    "/conversations/{conversation_id}/questions/{question_id}/resolve",
    response_model=QuestionRequest,
)
def resolve_question(
    conversation_id: str,
    question_id: str,
    payload: QuestionResolutionRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, object]:
    row = db.get(AgentQuestionRequest, question_id)
    if row is None or str(row.session_id) != conversation_id:
        raise HTTPException(status_code=404, detail={"code": "QUESTION_NOT_FOUND"})
    active_coordinator = coordinator(request)
    try:
        value = QuestionRepository(db).resolve(
            question_id=question_id,
            expected_version=payload.expected_version,
            answer=QuestionAnswer(
                selected_value=payload.selected_value,
                text=payload.text,
            ),
            actor="user",
        )
        db.commit()
    except (QuestionConflict, ValueError):
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail={"code": "QUESTION_CONFLICT", "message": "问题状态已变化，请刷新后重试。"},
        ) from None
    if value.status is QuestionStatus.ANSWERED:
        active_coordinator.wake(value.session_id)
    return value.model_dump(mode="json")


@router.post(
    "/conversations/{conversation_id}/runs/{run_id}/cancel",
    response_model=RunCancelledResponse,
)
def cancel_run(
    conversation_id: str,
    run_id: str,
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, object]:
    active_coordinator = coordinator(request)
    try:
        run = RunRepository(db).request_cancel(
            run_id=run_id,
            conversation_id=conversation_id,
        )
    except NoResultFound:
        db.rollback()
        raise HTTPException(status_code=404, detail={"code": "RUN_NOT_FOUND"}) from None
    running_invocations = ToolInvocationRepository(db).running_invocations_for_run(
        run_id=run_id,
    )
    db.commit()
    active_coordinator.cancel_invocations(running_invocations)
    active_coordinator.wake(str(run.session_id))
    return {"run_id": str(run.id), "status": str(run.status), "version": int(run.version or 0)}
