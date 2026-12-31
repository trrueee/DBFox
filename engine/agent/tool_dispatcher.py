"""Durable tool-call admission, execution, and settlement."""

from __future__ import annotations
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from engine.agent.answer_submission import ObservedNumbers
from engine.agent.control import LeaseAwareRunControl
from engine.agent.artifact import (
    Artifact,
    ArtifactPayloadContractResolver,
    ArtifactRelationType,
)
from engine.agent.definition import AgentDefinition
from engine.agent.execution_authority import (
    ApprovalAuthorityError,
    ApprovalAuthorityVerifier,
    ApprovalExpiredError,
)
from engine.agent.observation import (
    Observation,
    ObservationStatus,
)
from engine.agent.repositories.approval import ApprovalRepository
from engine.agent.repositories.artifact import (
    ArtifactDraftContractError,
    ArtifactRepository,
)
from engine.agent.repositories.run import RunRepository
from engine.agent.repositories.session import SessionRepository
from engine.agent.repositories.tool import ToolInvocationRepository
from engine.agent.resource_refs import (
    ProjectResourceProvider,
    ProjectResourceDescriptor,
    discover_resources_from_providers,
    resource_refs_for_run,
)
from engine.agent.session import SessionLease
from engine.agent.tool import ToolInvocation
from engine.agent.tool_settlement import ToolSettlement, TransientToolOutput
from engine.agent.turn import ModelToolCall
from engine.agent.working_state import RunWorkingStateAssembler
from engine.app.safe_errors import SafeLogOperation, log_unexpected_exception
from engine.errors import ToolInputError
from engine.representation import (
    ArtifactRepresentationContext,
    ArtifactRepresentationError,
    ArtifactRepresentationProvider,
    ArtifactRepresentationRequest,
    ArtifactRepresentationResult,
    execute_artifact_representation,
)
from engine.models import AgentApproval, AgentRun, AgentSession, AgentToolInvocation, AgentTurn
from engine.policy.authority import ExecutionAuthority
from engine.policy.gate import PolicyGate
from engine.tools.materialization import (
    ToolMaterialization,
    ToolVersionMismatch,
    require_current_tool,
    require_reconciliation_tool,
)
from engine.tools.builtin.control import SubmitAnswerCommand
from engine.tools.runtime import ToolExecutor, ToolRegistry
from engine.tools.runtime.attempt import (
    CompositeResourceResolver,
    ResourceScopeRef,
    ToolAttemptRequest,
    ToolImplementationIdentity,
    ToolInvocationContext,
)
from engine.tools.runtime.attempt_runner import IsolatedProcessAttemptRunner
from engine.tools.runtime.handler import ToolAttemptHandler
from engine.tools.runtime.resource_context import build_tool_scope_context
from engine.tools.runtime.resource_authority import bind_tool_invocation_resources
from engine.tools.runtime.base import (
    BaseTool,
    ControlCommand,
    ControlCommandContext,
    ControlDisposition,
    ToolRecoveryPolicy,
)
from engine.tools.runtime.executor import ToolExecutionControl
from engine.tools.runtime.result import ToolResult


ArtifactRepresentationProviderResolver = Callable[
    [str, str],
    ArtifactRepresentationProvider | None,
]


logger = logging.getLogger("dbfox.agent.tool_dispatcher")
_OUTPUT_CONTRACT_ERROR = "Tool output did not match its declared contract."


class ToolRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    question: str
    session_id: str
    run_id: str
    execution_mode: str
    frozen_resource_refs: tuple[ResourceScopeRef, ...] = ()


class ToolDispatchOutcome(StrEnum):
    REQUESTED = "requested"
    SETTLED = "settled"
    WAITING_APPROVAL = "waiting_approval"
    WAITING_INPUT = "waiting_input"


@dataclass(frozen=True)
class ToolDispatchResult:
    outcome: ToolDispatchOutcome
    provider_output: TransientToolOutput | None = None
    invocation: ToolInvocation | None = None


@dataclass(frozen=True)
class _PreparedToolExecution:
    tool: BaseTool
    state: dict[str, Any]
    request: ToolRequest
    execution_authority: ExecutionAuthority | None
    needs_reconciliation: bool


@dataclass(frozen=True)
class _CompletedToolExecution:
    """One finished attempt awaiting its short durable settlement transaction."""

    tool: BaseTool
    result: ToolResult
    needs_reconciliation: bool


class ToolDispatcher:
    """Own the durable boundary around model-authored tool calls."""

    def cancel_invocation(self, invocation_id: str, tool_name: str) -> None:
        """Request cancellation through the owning Tool implementation."""

        tool = self.registry.require(tool_name)
        if not isinstance(tool, BaseTool):
            raise TypeError(f"{tool_name} is not an executable tool")
        try:
            tool.cancel(invocation_id)
        except Exception as exc:
            logger.error(
                "Tool cancellation hook failed: tool=%s type=%s",
                tool_name,
                type(exc).__name__,
            )

    def __init__(
        self,
        *,
        session_factory: Callable[[], Session],
        registry: ToolRegistry,
        definition: AgentDefinition,
        executor: ToolExecutor,
        isolated_worker_command: tuple[str, ...] | None = None,
        resource_resolver: CompositeResourceResolver | None = None,
        resource_providers: tuple[ProjectResourceProvider, ...] = (),
        resource_discovery: Callable[[Session, str], tuple[ProjectResourceDescriptor, ...]] | None = None,
        artifact_representation_provider_resolver: (
            ArtifactRepresentationProviderResolver | None
        ) = None,
        artifact_payload_contract_resolver: (
            ArtifactPayloadContractResolver | None
        ) = None,
        runtime_snapshot_id: str = "",
    ) -> None:
        self.session_factory = session_factory
        self.registry = registry
        self.definition = definition
        self.executor = executor
        self.resource_resolver = (
            resource_resolver or CompositeResourceResolver().freeze()
        )
        self.resource_providers = resource_providers
        self.resource_discovery = resource_discovery
        self.artifact_representation_provider_resolver = (
            artifact_representation_provider_resolver
        )
        self.runtime_snapshot_id = str(runtime_snapshot_id)
        self.settlement = ToolSettlement(
            session_factory=self.session_factory,
            artifact_payload_contract_resolver=artifact_payload_contract_resolver,
        )
        self.isolated_runner = IsolatedProcessAttemptRunner(isolated_worker_command)
        self.attempt_handler = ToolAttemptHandler(
            registry=registry,
            resolver=CompositeResourceResolver(),
        )
        self.approval_authority = ApprovalAuthorityVerifier()

    def request(
        self,
        *,
        lease: SessionLease,
        run_id: str,
        turn_id: str,
        call: ModelToolCall,
        materialization: ToolMaterialization,
        control: LeaseAwareRunControl,
        release_on_stopper: bool = True,
        observed_numbers: ObservedNumbers | None = None,
    ) -> ToolDispatchResult:
        try:
            materialization.require(call.name)
        except KeyError:
            available = ", ".join(tool.name for tool in materialization.tools[:24])
            return self._reject_unavailable_call(
                lease=lease,
                run_id=run_id,
                turn_id=turn_id,
                call=call,
                materialization=materialization,
                error_code="UNKNOWN_TOOL",
                summary=(
                    "The requested tool is not available in this Turn. Use only a "
                    "tool from the supplied function definitions, with its exact function name. "
                    + (f"Available names: {available}. " if available else "This Turn exposes no functions. ")
                    + ("Additional names are in the supplied definitions. " if len(materialization.tools) > 24 else "")
                    + "No tool was executed for this call."
                ),
            )
        registered_function = self.registry.get(call.name)
        if registered_function is None:
            return self._reject_unavailable_call(
                lease=lease,
                run_id=run_id,
                turn_id=turn_id,
                call=call,
                materialization=materialization,
                error_code="TOOL_VERSION_CHANGED",
                summary=(
                    "The frozen tool implementation is no longer installed. Plan a "
                    "new call using the currently supplied function definitions."
                ),
            )
        with self.session_factory() as db:
            run = RunRepository(db).get(run_id)
            state = RunWorkingStateAssembler(
                db,
                self.definition,
            ).build(run)
            invocation_resource_refs: tuple[ResourceScopeRef, ...] = ()
            normalized_input: dict[str, Any] | None = None
            try:
                normalized_input = registered_function.input_model.model_validate(
                    call.arguments
                ).model_dump(mode="json", exclude_none=True)
            except ValidationError:
                # PolicyGate owns the stable, non-reflective input error contract.
                pass
            resource_error: ToolInputError | None = None
            if normalized_input is not None and isinstance(registered_function, BaseTool):
                aggregate = db.get(AgentSession, str(run.session_id))
                project_id = str(aggregate.project_id or "") if aggregate is not None else ""
                try:
                    artifact_authority: dict[
                        str,
                        tuple[ResourceScopeRef, ...],
                    ] = {}
                    for requirement in registered_function.execution.required_resources:
                        field = requirement.artifact_selector_field
                        if field is None:
                            continue
                        artifact_id = str(normalized_input.get(field) or "").strip()
                        artifact = (
                            ArtifactRepository(db, resource_discovery=self.resource_discovery).available_artifact(
                                session_id=str(run.session_id),
                                current_run_id=str(run.id),
                                artifact_id=artifact_id,
                            )
                            if artifact_id
                            else None
                        )
                        if artifact is None:
                            raise ToolInputError(
                                f"The Artifact selected by {field} is unavailable in this Run."
                            )
                        artifact_authority[field] = artifact.resource_refs
                    discovered = self.resource_discovery(db, run_id) if self.resource_discovery else discover_resources_from_providers(
                        db,
                        project_id,
                        self.resource_providers,
                    )
                    invocation_resource_refs = bind_tool_invocation_resources(
                        registered_function,
                        normalized_input,
                        discovered=discovered,
                        explicit_authority=resource_refs_for_run(db, run),
                        artifact_authority=artifact_authority,
                    )
                    state = {**state, "resource_refs": invocation_resource_refs}
                except ToolInputError as exc:
                    resource_error = exc
            if resource_error is not None:
                decision = {
                    "status": "blocked",
                    "reason": resource_error.message,
                    "risk_level": "danger",
                    "safe_args": normalized_input or {},
                    "error_code": "TOOL_RESOURCE_UNAVAILABLE",
                }
                policy_decision = None
            else:
                policy_decision = PolicyGate(self.registry, db).check(
                    state,
                    call.name,
                    call.arguments,
                    self.definition.execution_mode,
                )
                decision = policy_decision.model_dump(mode="json")
            invocations = ToolInvocationRepository(db)
            invocation = invocations.request(
                lease=lease,
                run_id=run_id,
                turn_id=turn_id,
                provider_call_id=call.id,
                tool_name=call.name,
                raw_input=call.arguments,
                materialization=materialization,
                policy_decision=decision,
                resource_refs=invocation_resource_refs,
            )
            if invocation.status.value == "waiting_approval":
                approvals = ApprovalRepository(db)
                if approvals.was_rejected_without_new_input(
                    run_id=run_id,
                    tool_name=invocation.tool_name,
                    input_hash=invocation.authorized_input_hash,
                ):
                    observation = invocations.settle(
                        lease=lease,
                        invocation_id=invocation.id,
                        status=ObservationStatus.REJECTED,
                        model_visible_summary=(
                            "The user already rejected this exact action. Do not request it again "
                            "unless the user provides new direction; choose a safe alternative or "
                            "explain the limitation."
                        ),
                        error_code="APPROVAL_PREVIOUSLY_REJECTED",
                        error_message="The exact action was already rejected by the user.",
                    )
                    db.commit()
                    return self._settled_result(call.id, observation)
                approvals.request(
                    lease=lease,
                    invocation_id=invocation.id,
                    policy_decision=decision,
                )
                if release_on_stopper:
                    SessionRepository(db).release(lease=lease)
                db.commit()
                return ToolDispatchResult(ToolDispatchOutcome.WAITING_APPROVAL)
            if invocation.status.value == "rejected":
                observation = invocations.settle(
                    lease=lease,
                    invocation_id=invocation.id,
                    status=ObservationStatus.REJECTED,
                    model_visible_summary=str(
                        decision.get("reason") or "Tool request rejected."
                    ),
                    error_code=(
                        str(decision.get("error_code") or "TOOL_POLICY_REJECTED")
                    ),
                    error_message="Tool request rejected.",
                )
                db.commit()
                return self._settled_result(call.id, observation)
            if isinstance(registered_function, ControlCommand):
                try:
                    command_input = registered_function.input_model.model_validate(
                        invocation.authorized_input
                    )
                    if isinstance(registered_function, SubmitAnswerCommand) and command_input.cited_artifact_ids:
                        sources, _ = ArtifactRepository(
                            db, resource_discovery=self.resource_discovery,
                        ).observed_public_sources(run_id)
                        available_ids = {artifact.id for artifact in sources}
                        missing = command_input.unavailable_citations(available_ids)
                        if missing:
                            raise ToolInputError(
                                "Unavailable citations (1-based part/position): " + ", ".join(missing)
                                + ". Recheck these claims against fresh observations in this Run. "
                                "Earlier runs and project notes are leads only. Resubmit supported claims "
                                "with their corresponding current public Artifact IDs."
                            )
                        if unmatched := command_input.unmatched_cells(observed_numbers):
                            raise ToolInputError(
                                "Result cell unavailable or value differs in answer part(s) "
                                + ", ".join(map(str, unmatched))
                                + ". Check the cited live result, 1-based row, exact column and computed value. "
                                "Round in the calculation before citing a rounded result."
                            )
                    command_result = registered_function.handle(
                        command_input,
                        ControlCommandContext(
                            db=db,
                            lease=lease,
                            run_id=run_id,
                            turn_id=turn_id,
                            invocation_id=invocation.id,
                        ),
                    )
                except ToolInputError as exc:
                    safe_message = exc.message.strip() or "The tool input is invalid."
                    observation = invocations.settle(
                        lease=lease,
                        invocation_id=invocation.id,
                        status=ObservationStatus.REJECTED,
                        model_visible_summary=safe_message,
                        contributes_progress=False,
                        error_code="TOOL_INPUT_INVALID",
                        error_message="The tool input is invalid.",
                    )
                    db.commit()
                    return self._settled_result(call.id, observation)
                if command_result.disposition is ControlDisposition.WAITING_INPUT:
                    if release_on_stopper:
                        SessionRepository(db).release(lease=lease)
                    db.commit()
                    return ToolDispatchResult(ToolDispatchOutcome.WAITING_INPUT)
                if command_result.output is None:
                    raise RuntimeError(
                        f"Control command {call.name} settled without output"
                    )
                output = registered_function.output_model.model_validate(
                    command_result.output
                ).model_dump(mode="json")
                observation = invocations.settle(
                    lease=lease,
                    invocation_id=invocation.id,
                    status=ObservationStatus.SUCCEEDED,
                    model_visible_summary=command_result.summary,
                    facts={
                        **command_result.facts,
                        "output": output,
                    },
                    contributes_progress=False,
                )
                db.commit()
                return self._settled_result(call.id, observation)
            db.commit()
        return ToolDispatchResult(
            ToolDispatchOutcome.REQUESTED,
            invocation=invocation,
        )

    def _reject_unavailable_call(
        self,
        *,
        lease: SessionLease,
        run_id: str,
        turn_id: str,
        call: ModelToolCall,
        materialization: ToolMaterialization,
        error_code: str,
        summary: str,
    ) -> ToolDispatchResult:
        with self.session_factory() as db:
            observation = ToolInvocationRepository(db).reject_unmaterialized(
                lease=lease,
                run_id=run_id,
                turn_id=turn_id,
                provider_call_id=call.id,
                tool_name=call.name,
                materialization=materialization,
                error_code=error_code,
                model_visible_summary=summary,
            )
            db.commit()
        return self._settled_result(call.id, observation)

    def execute_requested(
        self,
        lease: SessionLease,
        invocation: ToolInvocation,
        *,
        control: LeaseAwareRunControl,
    ) -> TransientToolOutput | None:
        completed = self.execute_requested_unsettled(
            lease,
            invocation,
            control=control,
        )
        if completed is None:
            return None
        return self.settle_executed(lease, invocation, completed, control=control)

    def execute_requested_unsettled(
        self,
        lease: SessionLease,
        invocation: ToolInvocation,
        *,
        control: LeaseAwareRunControl,
    ) -> _CompletedToolExecution | None:
        """Run one attempt without competing to allocate a durable Observation sequence."""
        prepared = self._prepare_execution(lease, invocation)
        if prepared is None:
            return None
        started = time.monotonic()
        try:
            result = self._run_prepared_execution(
                lease,
                invocation,
                prepared=prepared,
                control=control,
            )
        except ToolInputError as exc:
            # Scope revalidation happens before the tool leaf. Settle its refusal
            # like any other expected tool failure, preserving the frozen refs.
            unknown = prepared.needs_reconciliation
            result = ToolResult(
                name=invocation.tool_name, status="failed",
                error=(f"The interrupted action could not be reconciled: {exc} Do not repeat it until its outcome is verified."
                       if unknown else str(exc)),
                error_code="TOOL_OUTCOME_UNKNOWN" if unknown else exc.code,
                latency_ms=int((time.monotonic() - started) * 1_000),
            )
        if result is None:
            return None
        return _CompletedToolExecution(
            tool=prepared.tool,
            result=result,
            needs_reconciliation=prepared.needs_reconciliation,
        )

    def settle_executed(
        self,
        lease: SessionLease,
        invocation: ToolInvocation,
        completed: _CompletedToolExecution,
        *,
        control: LeaseAwareRunControl,
    ) -> TransientToolOutput:
        """Persist a completed attempt. Callers control ordering across a batch."""
        try:
            provider_output = self.settlement.settle(
                lease,
                invocation,
                tool=completed.tool,
                result=completed.result,
                needs_reconciliation=completed.needs_reconciliation,
            )
        except ArtifactDraftContractError as exc:
            log_unexpected_exception(
                logger,
                operation=SafeLogOperation.TOOL_RUNTIME_OUTPUT_CONTRACT_FAILED,
                exc=exc,
                fingerprint_subject={
                    "tool": invocation.tool_name,
                    "contract_hash": invocation.contract_hash,
                    "error_type": type(exc).__name__,
                },
            )
            provider_output = self.settlement.settle(
                lease,
                invocation,
                tool=completed.tool,
                result=completed.result.model_copy(
                    update={
                        "status": "failed",
                        "output": {
                            "status": "failed",
                            "error_code": "TOOL_OUTPUT_CONTRACT_FAILED",
                        },
                        "artifact_drafts": [],
                        "error": _OUTPUT_CONTRACT_ERROR,
                        "error_code": "TOOL_OUTPUT_CONTRACT_FAILED",
                    }
                ),
                needs_reconciliation=completed.needs_reconciliation,
            )
        control.checkpoint()
        return provider_output

    def _prepare_execution(
        self,
        lease: SessionLease,
        invocation: ToolInvocation,
    ) -> _PreparedToolExecution | None:
        execution_authority: ExecutionAuthority | None = None
        with self.session_factory() as db:
            run = RunRepository(db).get(invocation.run_id)
            state = RunWorkingStateAssembler(
                db,
                self.definition,
            ).build(run)
            request = self._tool_request(run, invocation.resource_refs)
            materialization = self._turn_materialization(db, invocation.turn_id)
            needs_reconciliation = (
                invocation.recovery_policy == ToolRecoveryPolicy.RECONCILE
                and invocation.attempt_count > 0
            )
            try:
                resolve_tool = (
                    require_reconciliation_tool
                    if needs_reconciliation
                    else require_current_tool
                )
                tool = resolve_tool(
                    self.registry,
                    materialization,
                    name=invocation.tool_name,
                    contract_hash=invocation.contract_hash,
                    owner_id=invocation.owner_id,
                    package_digest=invocation.package_digest,
                )
                if not isinstance(tool, BaseTool):
                    raise ToolVersionMismatch(
                        f"{invocation.tool_name} is no longer an executable data tool"
                    )
            except ToolVersionMismatch:
                interrupted = invocation.attempt_count > 0
                ToolInvocationRepository(db).settle(
                    lease=lease,
                    invocation_id=invocation.id,
                    status=(
                        ObservationStatus.UNKNOWN
                        if interrupted
                        else ObservationStatus.FAILED
                    ),
                    model_visible_summary=(
                        "The interrupted tool implementation is no longer available, "
                        "so its outcome cannot be proven."
                        if interrupted
                        else (
                            "The tool implementation changed while this call was pending. "
                            "Plan a new call using the currently available tool contract."
                        )
                    ),
                    error_code=(
                        "TOOL_OUTCOME_UNKNOWN"
                        if interrupted
                        else "TOOL_VERSION_CHANGED"
                    ),
                    error_message="Tool implementation changed before execution.",
                    retryable=False,
                )
                db.commit()
                return None

            if not needs_reconciliation:
                authorized, execution_authority = self._authorize_and_mark_running(
                    db,
                    lease=lease,
                    invocation=invocation,
                    run=run,
                    state=state,
                    interrupted_outcome_unresolved=invocation.attempt_count > 0,
                )
                if not authorized:
                    db.commit()
                    return None
            db.commit()

        return _PreparedToolExecution(
            tool=tool,
            state=state,
            request=request,
            execution_authority=execution_authority,
            needs_reconciliation=needs_reconciliation,
        )

    def _run_prepared_execution(
        self,
        lease: SessionLease,
        invocation: ToolInvocation,
        *,
        prepared: _PreparedToolExecution,
        control: LeaseAwareRunControl,
    ) -> ToolResult | None:
        tool = prepared.tool
        state = prepared.state
        request = prepared.request
        execution_authority = prepared.execution_authority

        frozen_impl = (
            ToolImplementationIdentity(
                owner_id=invocation.owner_id,
                package_digest=invocation.package_digest,
                runtime_snapshot_id=self.runtime_snapshot_id,
            )
            if invocation.owner_id is not None
            else None
        )

        def attempt_request(
            mode: str,
            scope_refs: tuple[ResourceScopeRef, ...],
        ) -> ToolAttemptRequest:
            return ToolAttemptRequest(
                mode=mode,
                tool_name=invocation.tool_name,
                frozen_tool_declared_version=invocation.declared_version,
                frozen_tool_contract_hash=invocation.contract_hash,
                invocation=ToolInvocationContext(
                    session_id=invocation.session_id,
                    run_id=invocation.run_id,
                    turn_id=invocation.turn_id,
                    invocation_id=invocation.id,
                    idempotency_key=invocation.idempotency_key,
                    scope_refs=scope_refs,
                ),
                authorized_input=invocation.authorized_input,
                attempt_timeout_ms=tool.execution.timeout_seconds * 1_000,
                implementation=frozen_impl,
            )


        def execute_leaf(tool_control: ToolExecutionControl) -> ToolResult:
            if tool.execution.backend == "isolated_process":
                with self.session_factory() as leaf_db:
                    scope_refs, _resources = build_tool_scope_context(
                        leaf_db,
                        request,
                        tool,
                        self.resource_resolver,
                        resource_discovery=self.resource_discovery,
                    )
                return self.isolated_runner.run(
                    request=attempt_request("execute", scope_refs),
                    control=tool_control,
                )
            with self.session_factory() as leaf_db:
                scope_refs, resources = build_tool_scope_context(
                    leaf_db,
                    request,
                    tool,
                    self.resource_resolver,
                    resource_discovery=self.resource_discovery,
                )
                artifacts = ArtifactRepository(leaf_db, resource_discovery=self.resource_discovery)

                def load_artifact(artifact_id: str) -> Artifact | None:
                    return artifacts.available_artifact(
                        session_id=request.session_id,
                        current_run_id=request.run_id,
                        artifact_id=artifact_id,
                    )

                def load_artifact_relations(
                    artifact_id: str,
                    relation: ArtifactRelationType,
                ) -> tuple[Artifact, ...]:
                    return artifacts.artifacts_relating_to_for_run(
                        session_id=request.session_id,
                        run_id=request.run_id,
                        artifact_id=artifact_id,
                        relation=relation,
                    )

                def read_artifact_representation(
                    artifact_id: str,
                    representation_type: str,
                    representation_request: ArtifactRepresentationRequest,
                ) -> ArtifactRepresentationResult:
                    artifact = load_artifact(artifact_id)
                    resolver = self.artifact_representation_provider_resolver
                    if artifact is None:
                        raise ArtifactRepresentationError(
                            "NOT_FOUND",
                            "The requested Artifact is unavailable in this Run.",
                            status_code=404,
                        )
                    provider = resolver(artifact.type, representation_type) if resolver else None
                    if provider is None:
                        raise ArtifactRepresentationError(
                            "UNSUPPORTED_REPRESENTATION",
                            "The Artifact does not provide the requested representation.",
                            status_code=409,
                        )
                    _, result = execute_artifact_representation(
                        artifact=artifact,
                        representation_type=representation_type,
                        request=representation_request,
                        provider=provider,
                        context=ArtifactRepresentationContext(
                            artifact_loader=load_artifact,
                        ),
                        expected_kind="json",
                    )
                    if not isinstance(result, ArtifactRepresentationResult):
                        raise TypeError("Canonical JSON representation dispatch returned a stream")
                    return result

                result = self.attempt_handler.run_with_resources(
                    attempt_request("execute", scope_refs),
                    resources,
                    cancellation_probe=tool_control.is_cancelled,
                    deadline=tool_control.deadline,
                    execution_authority=execution_authority,
                    metadata_session=leaf_db,
                    artifact_loader=load_artifact,
                    artifact_relation_loader=load_artifact_relations,
                    artifact_representation_reader=(
                        read_artifact_representation
                        if self.artifact_representation_provider_resolver is not None
                        else None
                    ),
                )
                if result.status == "success" and not tool_control.is_cancelled():
                    leaf_db.commit()
                    return result
                leaf_db.rollback()
                if tool_control.is_cancelled() and result.error_code is None:
                    return result.model_copy(
                        update={
                            "status": "failed",
                            "output": None,
                            "error": "Tool execution was cancelled.",
                            "error_code": "TOOL_CANCELLED",
                        }
                    )
                return result

        def record_attempt(attempt: int) -> None:
            if attempt <= 1:
                return
            with self.session_factory() as retry_db:
                ToolInvocationRepository(retry_db).record_retry(
                    lease=lease,
                    invocation_id=invocation.id,
                )
                retry_db.commit()

        result: ToolResult | None = None
        if prepared.needs_reconciliation:

            def reconcile_leaf(tool_control: ToolExecutionControl) -> ToolResult:
                if tool.execution.backend == "isolated_process":
                    with self.session_factory() as leaf_db:
                        scope_refs, _resources = build_tool_scope_context(
                            leaf_db,
                            request,
                            tool,
                            self.resource_resolver,
                            resource_discovery=self.resource_discovery,
                        )
                    return self.isolated_runner.run(
                        request=attempt_request("reconcile", scope_refs),
                        control=tool_control,
                    )
                with self.session_factory() as leaf_db:
                    scope_refs, resources = build_tool_scope_context(
                        leaf_db,
                        request,
                        tool,
                        self.resource_resolver,
                        resource_discovery=self.resource_discovery,
                    )
                    reconciled = self.attempt_handler.run_with_resources(
                        attempt_request("reconcile", scope_refs),
                        resources,
                        cancellation_probe=tool_control.is_cancelled,
                        deadline=tool_control.deadline,
                        execution_authority=execution_authority,
                        metadata_session=leaf_db,
                        artifact_loader=lambda artifact_id: ArtifactRepository(
                            leaf_db, resource_discovery=self.resource_discovery
                        ).available_artifact(
                            session_id=request.session_id,
                            current_run_id=request.run_id,
                            artifact_id=artifact_id,
                        ),
                        artifact_relation_loader=lambda artifact_id, relation: (
                            ArtifactRepository(leaf_db, resource_discovery=self.resource_discovery).artifacts_relating_to_for_run(
                                session_id=request.session_id,
                                run_id=request.run_id,
                                artifact_id=artifact_id,
                                relation=relation,
                            )
                        ),
                    )
                    leaf_db.rollback()
                    return reconciled

            result = self.executor.execute(
                tool=tool,
                scope_key=invocation.run_id,
                operation=reconcile_leaf,
                should_cancel=control.is_cancel_requested,
                cancel_action=None,
                on_attempt=None,
                deadline=control.deadline,
            )
            if result.error_code == "TOOL_RECONCILIATION_NOT_APPLIED":
                with self.session_factory() as db:
                    try:
                        require_current_tool(
                            self.registry,
                            self._turn_materialization(db, invocation.turn_id),
                            name=invocation.tool_name,
                            contract_hash=invocation.contract_hash,
                        )
                    except ToolVersionMismatch:
                        return ToolResult(
                            name=invocation.tool_name,
                            status="failed",
                            error=(
                                "The tool contract changed after the interrupted action "
                                "was proven not to have run. Submit a new tool call."
                            ),
                            error_code="TOOL_VERSION_CHANGED",
                            latency_ms=result.latency_ms,
                        )
                    run = RunRepository(db).get(invocation.run_id)
                    state = RunWorkingStateAssembler(
                        db,
                        self.definition,
                    ).build(run)
                    authorized, execution_authority = self._authorize_and_mark_running(
                        db,
                        lease=lease,
                        invocation=invocation,
                        run=run,
                        state=state,
                        interrupted_outcome_unresolved=False,
                    )
                    if not authorized:
                        db.commit()
                        return None
                    db.commit()
                result = None

        def cancel_tool() -> None:
            self.cancel_invocation(invocation.id, invocation.tool_name)

        if result is None:
            result = self.executor.execute(
                tool=tool,
                scope_key=invocation.run_id,
                operation=execute_leaf,
                should_cancel=control.is_cancel_requested,
                cancel_action=cancel_tool,
                on_attempt=record_attempt,
                deadline=control.deadline,
            )

        return result

    @staticmethod
    def _settled_result(
        call_id: str,
        observation: Observation,
    ) -> ToolDispatchResult:
        return ToolDispatchResult(
            ToolDispatchOutcome.SETTLED,
            provider_output=TransientToolOutput(
                call_id=call_id,
                output=observation.model_output,
            ),
        )

    def _authorize_and_mark_running(
        self,
        db: Session,
        *,
        lease: SessionLease,
        invocation: ToolInvocation,
        run: AgentRun,
        state: dict[str, Any],
        interrupted_outcome_unresolved: bool,
    ) -> tuple[bool, ExecutionAuthority | None]:
        """Revalidate authority immediately before a side-effecting attempt."""

        state = {**state, "resource_refs": invocation.resource_refs}
        decision = PolicyGate(self.registry, db).check(
            state,
            invocation.tool_name,
            invocation.authorized_input,
            self.definition.execution_mode,
        )
        invocation_row = db.get(AgentToolInvocation, invocation.id)
        approval = (
            db.get(AgentApproval, invocation_row.approval_id)
            if invocation_row is not None and invocation_row.approval_id
            else None
        )
        execution_authority = None
        approved_request = (
            decision.status == "approval_required"
            and approval is not None
            and approval.status == "approved"
        )
        if approved_request:
            try:
                execution_authority = self.approval_authority.verify(
                    invocation=invocation,
                    approval=approval,
                    decision=decision,
                    resource_ref=(
                        ResourceScopeRef.model_validate(
                            decision.approval.get("resource_ref")
                        )
                        if isinstance(decision.approval, dict)
                        and decision.approval.get("resource_ref") is not None
                        else None
                    ),
                )
            except ApprovalExpiredError as exc:
                ToolInvocationRepository(db).settle(
                    lease=lease,
                    invocation_id=invocation.id,
                    status=(
                        ObservationStatus.UNKNOWN
                        if interrupted_outcome_unresolved
                        else ObservationStatus.REJECTED
                    ),
                    model_visible_summary=(
                        "The interrupted action cannot be retried because its "
                        "approval grant expired."
                        if interrupted_outcome_unresolved
                        else (
                            "The approval grant expired before execution. "
                            "Request approval again with the current action."
                        )
                    ),
                    error_code=(
                        "TOOL_OUTCOME_UNKNOWN"
                        if interrupted_outcome_unresolved
                        else "TOOL_APPROVAL_EXPIRED"
                    ),
                    error_message=str(exc),
                )
                return False, None
            except ApprovalAuthorityError as exc:
                ToolInvocationRepository(db).settle(
                    lease=lease,
                    invocation_id=invocation.id,
                    status=(
                        ObservationStatus.UNKNOWN
                        if interrupted_outcome_unresolved
                        else ObservationStatus.REJECTED
                    ),
                    model_visible_summary=(
                        "The interrupted action cannot be retried under the current "
                        "approval, so its outcome remains unknown."
                        if interrupted_outcome_unresolved
                        else (
                            "The approval no longer matches the canonical action. "
                            "Revalidate the action before requesting approval again."
                        )
                    ),
                    error_code=(
                        "TOOL_OUTCOME_UNKNOWN"
                        if interrupted_outcome_unresolved
                        else "TOOL_APPROVAL_STALE"
                    ),
                    error_message=str(exc),
                )
                return False, None
        if decision.status != "allowed" and execution_authority is None:
            ToolInvocationRepository(db).settle(
                lease=lease,
                invocation_id=invocation.id,
                status=(
                    ObservationStatus.UNKNOWN
                    if interrupted_outcome_unresolved
                    else ObservationStatus.REJECTED
                ),
                model_visible_summary=(
                    "The interrupted action cannot be retried under the current "
                    "policy, so its outcome remains unknown."
                    if interrupted_outcome_unresolved
                    else decision.reason
                ),
                error_code=(
                    "TOOL_OUTCOME_UNKNOWN"
                    if interrupted_outcome_unresolved
                    else "TOOL_POLICY_CHANGED"
                ),
                error_message="Tool permission changed before execution.",
            )
            return False, None
        ToolInvocationRepository(db).mark_running(
            lease=lease,
            invocation_id=invocation.id,
        )
        return True, execution_authority

    def pending_invocations(self, run_id: str) -> list[ToolInvocation]:
        with self.session_factory() as db:
            return ToolInvocationRepository(db).requested_for_run(run_id)

    @staticmethod
    def tool_budget_usage(db: Session, run_id: str) -> int:
        """Count calls using the same frozen interaction semantics as dispatch."""
        rows = db.execute(
            select(
                AgentToolInvocation.tool_name,
                AgentToolInvocation.error_code,
                AgentTurn.tool_materialization_json,
            )
            .join(AgentTurn, AgentTurn.id == AgentToolInvocation.turn_id)
            .where(AgentToolInvocation.run_id == run_id)
        ).all()
        count = 0
        for tool_name, error_code, materialization_json in rows:
            materialization = ToolMaterialization.model_validate_json(
                str(materialization_json)
            )
            try:
                tool = materialization.require(str(tool_name))
            except KeyError:
                # Dispatch records unavailable names as rejections without
                # spending the execution budget. Restore the same accounting.
                if error_code != "UNKNOWN_TOOL":
                    raise
                continue
            if tool.kind != "control":
                count += 1
        return count

    @staticmethod
    def _turn_materialization(
        db: Session,
        turn_id: str,
    ) -> ToolMaterialization:
        turn = db.get(AgentTurn, turn_id)
        if turn is None:
            raise ValueError("ToolInvocation references a missing Turn")
        return ToolMaterialization.model_validate_json(
            str(turn.tool_materialization_json)
        )

    def _tool_request(
        self,
        run: AgentRun,
        resource_refs: tuple[ResourceScopeRef, ...],
    ) -> ToolRequest:
        return ToolRequest(
            question=str(run.question),
            session_id=str(run.session_id),
            run_id=str(run.id),
            execution_mode=self.definition.execution_mode,
            frozen_resource_refs=resource_refs,
        )
