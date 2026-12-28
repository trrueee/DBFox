"""Generic typed operation endpoint for Runtime DLC management RPCs."""

from __future__ import annotations

import asyncio
import json
from threading import Event
from uuid import uuid4
import logging
from typing import Annotated, Any

from fastapi import APIRouter, Header, HTTPException, Request, Response, status
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from engine.db import SessionLocal
from engine.dlc.api import DlcOperationContext, DlcOperationError, OperationFrame
from engine.models import Project
from engine.resource import ResourceScopeRef
from engine.attachments import AttachmentError, AttachmentService, require_session
from engine.runtime_composition import (
    build_dlc_action_runs_host,
    get_active_runtime_snapshot,
)
from engine.security.credential_lease import CredentialLeaseSaga

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/dlcs", tags=["dlc_operations"])

MAX_DLC_OPERATION_INPUT_BYTES = 10 * 1024 * 1024  # 10 MiB
PLATFORM_MAX_DLC_OPERATION_OUTPUT_BYTES = 10 * 1024 * 1024  # 10 MiB host ceiling


def _session_frame(
    session_id: str | None, project_id: str | None, spec: Any, item: Any, snapshot: Any,
) -> OperationFrame:
    """Match the declared input before invoking the existing Representation authority."""
    from engine.api.agent_results import _resolve, _root_artifact
    from engine.agent.repositories.artifact import ArtifactRepository
    from engine.representation import (
        DATAFRAME_REPRESENTATION_TYPE, ArtifactRepresentationError,
        ArtifactRepresentationRequest, ArtifactRepresentationResult,
    )

    def unavailable(status_code: int = 409) -> HTTPException:
        return HTTPException(status_code, detail={
            "code": "OPERATION_FRAME_UNAVAILABLE", "message": "无法核对当前会话的结果版本或访问权限。",
        })

    if not session_id or not project_id or "session_dataframe" not in spec.capabilities:
        raise unavailable(404)
    artifact_id = getattr(item, "artifact_id", None)
    version = getattr(item, "artifact_version", None)
    if not isinstance(artifact_id, str) or type(version) is not int:
        raise unavailable(404)
    with SessionLocal() as db:
        try:
            session = require_session(db, session_id)
            source = _root_artifact(ArtifactRepository(db), artifact_id)
            if (str(session.project_id) != project_id or source.session_id != session_id
                    or (source.type, source.schema_version) not in spec.frame_sources):
                raise unavailable(404)
            if source.version != version or get_active_runtime_snapshot() is not snapshot:
                raise unavailable()
            current, _, read = _resolve(
                db, artifact_id, DATAFRAME_REPRESENTATION_TYPE,
                ArtifactRepresentationRequest(operation="page", parameters={
                    "page": 1, "page_size": 500, "count_mode": "exact",
                }),
                expected_kind="json", session_id=session_id,
            )
            if (current != source or not isinstance(read, ArtifactRepresentationResult)
                    or get_active_runtime_snapshot() is not snapshot):
                raise unavailable()
            return OperationFrame(source.id, source.version, source.type, source.schema_version,
                                  source.run_id, read)
        except (AttachmentError, ArtifactRepresentationError) as exc:
            raise unavailable(404 if getattr(exc, "status_code", None) == 404 else 409) from None
        except HTTPException:
            raise
        except Exception:
            raise unavailable() from None


def _credential_references(spec, input_data: Any) -> frozenset[str]:
    if spec.credential_references is None:
        return frozenset()
    values = spec.credential_references(input_data)
    if not isinstance(values, frozenset) or any(
        not isinstance(value, str) or not value.strip() for value in values
    ):
        raise RuntimeError("DLC credential reference extractor returned an invalid set")
    return frozenset(value.strip() for value in values)


def _claim_operation_credentials(
    *,
    lease_id: str,
    references: frozenset[str],
    dlc_id: str,
    operation_name: str,
    project_id: str | None,
) -> None:
    with SessionLocal() as db:
        CredentialLeaseSaga(db).claim(
            lease_id,
            set(references),
            owner_id=dlc_id,
            owner_operation=operation_name,
            owner_project_id=project_id,
        )
        db.commit()


def _recover_operation_credentials(
    *,
    lease_id: str,
    dlc_id: str,
    snapshot,
) -> None:
    probes = {
        item.owner_id: item.probe
        for item in snapshot.credential_reference_probes
    }
    try:
        with SessionLocal() as db:
            CredentialLeaseSaga(db, reference_probes=probes).recover_claim(
                lease_id,
                owner_id=dlc_id,
            )
    except Exception:
        # The claim remains durable and startup recovery will retry.  Never mask
        # the operation's original failure or guess that the secret is unused.
        logger.exception(
            "Credential claim recovery deferred lease_id=%s dlc_id=%s",
            lease_id,
            dlc_id,
        )


def _verify_operation_credentials(
    *,
    lease_id: str,
    dlc_id: str,
    snapshot,
) -> None:
    probes = {
        item.owner_id: item.probe
        for item in snapshot.credential_reference_probes
    }
    with SessionLocal() as db:
        settled = CredentialLeaseSaga(
            db,
            reference_probes=probes,
        ).recover_claim(lease_id, owner_id=dlc_id)
    if settled is not True:
        raise RuntimeError(
            "DLC operation returned success before credential ownership was durable"
        )


@router.post(
    "/{dlc_id}/operations/{operation_name}",
    status_code=status.HTTP_200_OK,
    summary="Invoke a registered DLC management operation",
)
async def invoke_dlc_operation(
    dlc_id: str,
    operation_name: str,
    request: Request,
    credential_lease_id: Annotated[
        str | None,
        Header(alias="X-Credential-Lease-Id"),
    ] = None,
) -> Any:
    """Execute a typed DLC operation with input/output bounds and single-call semantics."""
    snapshot = get_active_runtime_snapshot()
    op_contrib = snapshot.get_operation(dlc_id, operation_name)
    if op_contrib is None:
        # Check if DLC is active
        is_dlc_active = any(d.dlc_id == dlc_id for d in snapshot.active_dlcs)
        if not is_dlc_active:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "code": "DLC_NOT_ACTIVE",
                    "message": f"DLC '{dlc_id}' is not currently active.",
                },
            )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "OPERATION_NOT_FOUND",
                "message": f"Operation '{operation_name}' not found for DLC '{dlc_id}'.",
            },
        )

    spec = op_contrib.spec

    # 1. Enforce input size bound before buffering
    content_length_header = request.headers.get("content-length")
    if content_length_header:
        try:
            content_length = int(content_length_header)
            if content_length > MAX_DLC_OPERATION_INPUT_BYTES:
                raise HTTPException(
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    detail={
                        "code": "INPUT_SIZE_EXCEEDED",
                        "message": f"Request body size ({content_length} bytes) exceeds limit of {MAX_DLC_OPERATION_INPUT_BYTES} bytes.",
                    },
                )
        except ValueError:
            pass

    body_chunks: list[bytes] = []
    total_bytes = 0
    async for chunk in request.stream():
        total_bytes += len(chunk)
        if total_bytes > MAX_DLC_OPERATION_INPUT_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail={
                    "code": "INPUT_SIZE_EXCEEDED",
                    "message": f"Request body size exceeds limit of {MAX_DLC_OPERATION_INPUT_BYTES} bytes.",
                },
            )
        body_chunks.append(chunk)
    body_bytes = b"".join(body_chunks)

    # 2. Parse JSON body
    try:
        raw_input = json.loads(body_bytes.decode("utf-8")) if body_bytes else {}
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "INVALID_JSON",
                "message": f"Failed to parse request JSON: {exc}",
            },
        ) from exc

    # 3. Validate input model
    try:
        input_data = spec.input_model.model_validate(raw_input)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": "INVALID_OPERATION_INPUT",
                "message": "Operation input validation failed.",
                "errors": exc.errors(),
            },
        ) from exc

    # 4. Validate scope authority
    project_id: str | None = None
    session_id: str | None = None
    operation_refs: tuple[ResourceScopeRef, ...] = ()
    if spec.scope == "project":
        project_id = request.query_params.get("project_id") or request.headers.get("x-project-id")
        if not project_id and isinstance(raw_input, dict):
            project_id = raw_input.get("project_id")
        if not project_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "code": "MISSING_PROJECT_ID",
                    "message": f"Operation '{operation_name}' is project-scoped and requires a valid project_id.",
                },
            )
        with SessionLocal() as db:
            project_row = db.get(Project, project_id)
            if project_row is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail={
                        "code": "PROJECT_NOT_FOUND",
                        "message": f"Project '{project_id}' does not exist.",
                    },
                )

    if spec.scope == "session":
        session_id = request.query_params.get("session_id")
        if not session_id:
            raise HTTPException(400, detail={"code": "MISSING_SESSION_ID", "message": "This operation requires a conversation."})
        with SessionLocal() as db:
            try:
                aggregate = require_session(db, session_id)
                project_id = str(aggregate.project_id or "")
                expected_project = request.query_params.get("project_id")
                if expected_project is not None and expected_project != project_id:
                    raise AttachmentError("SESSION_SCOPE_MISMATCH", "会话不属于指定项目。", 404)
                operation_refs = tuple(d.to_scope_ref() for d in AttachmentService(db).descriptors(session_id, staged=True))
            except AttachmentError as exc:
                raise HTTPException(exc.status, detail={"code": exc.code, "message": str(exc)}) from None

    def resolve_operation_resource(ref):
        with SessionLocal() as db:
            service = AttachmentService(db)
            if session_id is None:
                raise DlcOperationError(code="RESOURCE_UNAVAILABLE", message="Conversation scope is required.")
            try:
                service.owned(session_id, ref.id)
                return service.resolve(ref)
            except AttachmentError as exc:
                raise DlcOperationError(code=exc.code, message=str(exc), status_code=409) from None

    # 5. Build execution context
    cancelled = Event()
    run_python = None
    if (dlc_id, operation_name) == ("dbfox.data", "flows.run"):
        from engine.pi_host.flow_python import run_local

        def reviewed_python(**job):
            if input_data.reviewed.get(job["node"]) != job["code"]:
                raise DlcOperationError(code="FLOW_REVIEW_REQUIRED", message="请先确认本次 Python 代码。")
            return run_local(**job)

        run_python = reviewed_python

    ctx = DlcOperationContext(
        run_python=run_python,
        invocation_id="operation_" + uuid4().hex,
        is_cancelled=cancelled.is_set,
        dlc_id=dlc_id,
        operation_name=operation_name,
        project_id=project_id,
        session_id=session_id,
        resource_refs=operation_refs,
        frame=(
            await run_in_threadpool(_session_frame, session_id, project_id, spec, input_data, snapshot)
            if spec.frame_sources else None
        ),
        resource_resolver=resolve_operation_resource if session_id else None,
        action_runs=(
            build_dlc_action_runs_host(
                dlc_id=dlc_id,
                project_id=project_id,
                snapshot=snapshot,
                session_factory=SessionLocal,
                selected_attachment=(
                    ResourceScopeRef(kind="dbfox.core.attachment", id=input_data.attachment_id,
                                     version=input_data.source_hash)
                    if (dlc_id, operation_name) == ("dbfox.data", "flows.import") else None
                ),
            )
            if project_id is not None
            else None
        ),
    )

    try:
        credential_references = _credential_references(spec, input_data)
    except Exception as exc:
        logger.error(
            "Credential reference extraction failed for operation '%s' in DLC '%s'",
            operation_name,
            dlc_id,
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "code": "CREDENTIAL_REFERENCE_EXTRACTION_FAILED",
                "message": "Operation credential contract failed.",
            },
        ) from exc

    if spec.credential_lease_required and credential_references and not credential_lease_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "CREDENTIAL_LEASE_REQUIRED",
                "message": "This operation requires a server-issued credential lease.",
            },
        )
    if credential_lease_id and not credential_references:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "CREDENTIAL_LEASE_INVALID",
                "message": "Credential lease has no matching operation references.",
            },
        )
    if credential_lease_id:
        _claim_operation_credentials(
            lease_id=credential_lease_id,
            references=credential_references,
            dlc_id=dlc_id,
            operation_name=operation_name,
            project_id=project_id,
        )

    # A supervised Python process also polls this event. Never replay after disconnection.
    async def monitor() -> None:
        while not await request.is_disconnected():
            await asyncio.sleep(0.15)
        cancelled.set()
        if spec.cancel is not None:
            await run_in_threadpool(spec.cancel, ctx.invocation_id)

    async def execute_once():
        if spec.cancel is None and ctx.run_python is None:
            return await run_in_threadpool(spec.handler, input_data, ctx)
        watcher = asyncio.create_task(monitor())
        try:
            return await run_in_threadpool(spec.handler, input_data, ctx)
        except asyncio.CancelledError:
            cancelled.set()
            if spec.cancel is not None:
                await run_in_threadpool(spec.cancel, ctx.invocation_id)
            raise
        finally:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)

    try:
        result = await execute_once()
    except DlcOperationError as exc:
        if credential_lease_id:
            _recover_operation_credentials(
                lease_id=credential_lease_id,
                dlc_id=dlc_id,
                snapshot=snapshot,
            )
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    except Exception as exc:
        if credential_lease_id:
            _recover_operation_credentials(
                lease_id=credential_lease_id,
                dlc_id=dlc_id,
                snapshot=snapshot,
            )
        logger.error(
            f"Operation '{operation_name}' for DLC '{dlc_id}' failed: {exc}",
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "code": "OPERATION_EXECUTION_FAILED",
                "message": f"Operation execution failed: {type(exc).__name__}",
            },
        ) from exc

    # 7. Validate output model
    try:
        if isinstance(result, spec.output_model):
            validated_output = result
        else:
            validated_output = spec.output_model.model_validate(result)
        output_dict = validated_output.model_dump(mode="json")
    except Exception as exc:
        if credential_lease_id:
            _recover_operation_credentials(
                lease_id=credential_lease_id,
                dlc_id=dlc_id,
                snapshot=snapshot,
            )
        logger.error(
            f"Operation '{operation_name}' for DLC '{dlc_id}' produced invalid output: {exc}",
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "code": "INVALID_OPERATION_OUTPUT",
                "message": "Operation handler returned output that does not match its output model.",
            },
        ) from exc


    # 8. Check max output bytes against effective limit (min of spec limit and platform hard ceiling)
    effective_max_output = min(
        int(spec.max_output_bytes or 0) if int(spec.max_output_bytes or 0) > 0 else PLATFORM_MAX_DLC_OPERATION_OUTPUT_BYTES,
        PLATFORM_MAX_DLC_OPERATION_OUTPUT_BYTES,
    )
    output_json_bytes = json.dumps(output_dict).encode("utf-8")
    if len(output_json_bytes) > effective_max_output:
        if credential_lease_id:
            _recover_operation_credentials(
                lease_id=credential_lease_id,
                dlc_id=dlc_id,
                snapshot=snapshot,
            )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "code": "OUTPUT_SIZE_EXCEEDED",
                "message": f"Operation output size ({len(output_json_bytes)} bytes) exceeds effective limit of {effective_max_output} bytes.",
            },
        )

    if credential_lease_id:
        try:
            _verify_operation_credentials(
                lease_id=credential_lease_id,
                dlc_id=dlc_id,
                snapshot=snapshot,
            )
        except Exception as exc:
            logger.error(
                "Credential adoption verification failed for operation '%s' in DLC '%s'",
                operation_name,
                dlc_id,
                exc_info=True,
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail={
                    "code": "CREDENTIAL_ADOPTION_NOT_DURABLE",
                    "message": "Operation did not durably adopt its credential references.",
                },
            ) from exc

    return Response(
        content=output_json_bytes,
        media_type="application/json",
        status_code=status.HTTP_200_OK,
    )
