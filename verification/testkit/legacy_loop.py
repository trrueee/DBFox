# Historical fixture for pre-Pi regression cases. Never shipped with DBFox.
"""The single explicit ReAct-style DBFox Agent execution loop."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from functools import partial
from threading import Event
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from engine.agent.completion import CompletionDecision, CompletionGate, CompletionKind
from engine.agent.control import (
    LeaseAwareRunControl,
    ModelPricing,
    RunCancellationRequested,
    RunControlError,
    RunLeaseLost,
    UsageCharge,
)
from engine.agent.context import ContextAssembler, ContextSnapshot
from engine.agent.compaction import ContextCompactor, RECENT_VERBATIM_TURNS
from engine.agent.context_budget import ContextBudgetExceeded
from engine.agent.context_fragment import ContextContributor
from engine.agent.resource_refs import (
    ProjectResourceProvider,
    ProjectResourceDescriptor,
    load_resource_refs,
)
from engine.agent.guidance import (
    CapabilityGuidanceContribution,
    materialize_capability_guidance,
)
from engine.agent.definition import AgentDefinition, DEFAULT_AGENT_DEFINITION
from engine.agent.events import LIVE_STREAM_HUB, LiveStreamHub
from engine.agent.progress_guard import ProgressGuard
from engine.agent.prompt import PromptAssembler
from engine.agent.providers import (
    PROVIDER_RESPONSES,
    SUPPORTED_PROVIDERS,
    build_provider_adapter,
    project_tool_schemas,
)
from engine.agent.repositories.run import RunRepository
from engine.agent.repositories.session import SessionRepository
from engine.agent.repositories.tool import ToolInvocationRepository
from engine.agent.response import CompletionDisposition, CompletionLimitationCode
from engine.agent.session import SessionLease
from engine.agent.tool_dispatcher import (
    ArtifactRepresentationProviderResolver,
    ToolDispatchOutcome,
    ToolDispatcher,
)
from engine.agent.artifact import Artifact, ArtifactPayloadContractResolver
from engine.representation import ArtifactRepresentationDescriptor
from engine.agent.run import RunPhase
from engine.agent.turn import (
    ModelTurnResult,
    TurnStreamAssembler,
    TurnStreamCancelled,
    TurnStreamError,
    TurnStreamItem,
    TurnTermination,
    ModelStreamTimeouts,
)
from engine.app.safe_errors import fixed_error_detail
from engine.llm.config import (
    LlmConfigurationError,
    resolve_product_llm_config_from_credential,
)
from engine.llm.endpoint_policy import LlmEndpointPolicyError
from verification.testkit.model_capabilities import resolve_model_limits
from engine.json_codec import load_object
from engine.models import AgentRun, AgentSessionInput, AgentTurn
from engine.tools.materialization import ToolMaterialization, materialize_tools
from engine.tools.runtime import ToolExecutionTask, ToolExecutor, ToolMediaReference, ToolRegistry
from engine.tools.runtime.attempt import CompositeResourceResolver
from engine.agent.terminalizer import Terminalizer
from engine.agent.turn_recorder import RunTurnRecorder
from engine.agent.working_state import RunWorkingStateAssembler


class ModelAdapter(Protocol):
    def stream(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        timeout_seconds: float | None = None,
        stream_timeouts: ModelStreamTimeouts | None = None,
        cancellation_probe: Callable[[], bool] | None = None,
    ) -> Iterable[TurnStreamItem]: ...


class ProviderSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    credential_id: str | None
    api_base: str | None = None
    model_name: str | None = None
    model_digest: str | None = None
    provider: str = PROVIDER_RESPONSES

    @classmethod
    def from_run(cls, run: AgentRun) -> ProviderSettings:
        payload = load_object(str(run.request_json or "{}"))
        explicit = str(payload.get("provider") or "").strip()
        return cls(
            credential_id=str(run.llm_credential_id) if run.llm_credential_id else None,
            api_base=str(run.api_base) if run.api_base else None,
            model_name=str(run.model_name) if run.model_name else None,
            model_digest=payload.get("model_digest"),
            provider=explicit or PROVIDER_RESPONSES,
        )


@dataclass(frozen=True)
class _PreparedTurn:
    turn_id: str
    context: ContextSnapshot
    messages: list[dict[str, Any]]
    tools: ToolMaterialization
    provider_tools: list[dict[str, Any]]
    provider_settings: ProviderSettings


@dataclass
class _ExecutionState:
    control: LeaseAwareRunControl
    provider_settings: ProviderSettings
    pricing: ModelPricing | None
    tool_count: int
    completed_turn_count: int
    finalizing: bool = False
    answer_result: ModelTurnResult = field(default_factory=ModelTurnResult)
    transient_tool_outputs: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class _PlannedToolCall:
    call: Any
    invocation: Any
    frozen_tool: Any | None
    counts_toward_budget: bool
    provider_call_index: int


_FINALIZATION_TOOL_NAMES = frozenset({"update_plan", "submit_answer"})


def build_remote_model_adapter(settings: ProviderSettings) -> ModelAdapter:
    config = resolve_product_llm_config_from_credential(
        llm_credential_id=settings.credential_id,
        api_base=settings.api_base,
        model_name=settings.model_name,
    )
    return build_provider_adapter(settings.provider, config)


class RunLoop:
    """Dynamic model/tool loop with short transactions around external calls."""

    def __init__(
        self,
        *,
        session_factory: Callable[[], Session],
        model_factory: Callable[
            [ProviderSettings], ModelAdapter
        ] = build_remote_model_adapter,
        registry: ToolRegistry,
        context_contributors: tuple[Callable[[Session], ContextContributor], ...],
        capability_guidance: tuple[CapabilityGuidanceContribution, ...] | None = None,
        completion: CompletionGate,
        definition: AgentDefinition = DEFAULT_AGENT_DEFINITION,
        strict_tool_inputs: bool = True,
        live_stream: LiveStreamHub = LIVE_STREAM_HUB,
        tool_executor: ToolExecutor | None = None,
        resource_resolver: CompositeResourceResolver | None = None,
        resource_providers: tuple[ProjectResourceProvider, ...] = (),
        resource_discovery: Callable[[Session, str], tuple[ProjectResourceDescriptor, ...]] | None = None,
        artifact_representation_provider_resolver: (
            ArtifactRepresentationProviderResolver | None
        ) = None,
        artifact_representation_describer: (
            Callable[[Artifact], tuple[ArtifactRepresentationDescriptor, ...]] | None
        ) = None,
        artifact_payload_contract_resolver: (
            ArtifactPayloadContractResolver | None
        ) = None,
        runtime_snapshot_id: str = "",
        pricing_resolver: (
            Callable[[ProviderSettings], ModelPricing | None] | None
        ) = None,
    ) -> None:
        self.session_factory = session_factory
        self.model_factory = model_factory
        self.registry = registry
        if not self.registry.frozen:
            self.registry.freeze()
        self.definition = definition
        self.strict_tool_inputs = strict_tool_inputs
        self.live_stream = live_stream
        self.turn_recorder = RunTurnRecorder(
            session_factory=self.session_factory,
            live_stream=self.live_stream,
        )
        self._owns_tool_executor = tool_executor is None
        self.tool_executor = tool_executor or ToolExecutor()
        self.pricing_resolver = pricing_resolver or (lambda _settings: None)
        self.prompts = PromptAssembler()
        self.compactor = ContextCompactor()
        self.context_contributors = context_contributors
        self.resource_providers = resource_providers
        self.resource_discovery = resource_discovery
        self.artifact_representation_describer = artifact_representation_describer
        self.artifact_representation_provider_resolver = artifact_representation_provider_resolver
        self.capability_guidance = capability_guidance or ()
        self.completion = completion
        self.tool_dispatcher = ToolDispatcher(
            session_factory=self.session_factory,
            registry=self.registry,
            definition=self.definition,
            executor=self.tool_executor,
            resource_resolver=resource_resolver,
            resource_providers=resource_providers,
            resource_discovery=resource_discovery,
            artifact_representation_provider_resolver=(
                artifact_representation_provider_resolver
            ),
            artifact_payload_contract_resolver=artifact_payload_contract_resolver,
            runtime_snapshot_id=runtime_snapshot_id,
        )
        self.terminalizer = Terminalizer(
            session_factory=self.session_factory,
            resource_discovery=resource_discovery,
        )

    def execute(
        self,
        *,
        lease: SessionLease,
        run_id: str,
        lease_lost: Event | None = None,
    ) -> None:
        state: _ExecutionState | None = None
        try:
            state = self._initialize_execution(
                lease=lease,
                run_id=run_id,
                lease_lost=lease_lost,
            )
            if (
                self.definition.limits.cost_budget_usd is not None
                and state.pricing is None
            ):
                raise RunControlError(
                    "AGENT_COST_PRICING_UNAVAILABLE",
                    "当前模型未配置可核算价格，无法执行带费用上限的分析。",
                )
            state.control.checkpoint()
            self._execute_pending_invocations(lease, run_id, state)

            for turn_count in range(
                state.completed_turn_count + 1,
                self.definition.limits.max_turns + 1,
            ):
                # Starting another turn retires the previous answer candidate.
                state.answer_result = ModelTurnResult()
                state.control.checkpoint()
                if self._should_enter_finalization(state, turn_count=turn_count):
                    self._activate_finalization(
                        lease,
                        run_id,
                        state,
                        turns_remaining=(
                            self.definition.limits.max_turns - turn_count + 1
                        ),
                        reason=(
                            "The Run reached its finalization reserve. Synthesize the "
                            "best supported answer without starting new analysis."
                        ),
                    )
                prepared = self._prepare_turn(
                    lease,
                    run_id,
                    finalizing=state.finalizing,
                    tool_output_overrides=state.transient_tool_outputs,
                )
                result = self._run_model_turn(
                    lease=lease,
                    run_id=run_id,
                    prepared=prepared,
                    state=state,
                )
                if result is None:
                    continue

                if result.tool_calls:
                    if self._dispatch_tool_calls(
                        lease=lease,
                        run_id=run_id,
                        prepared=prepared,
                        result=result,
                        state=state,
                    ):
                        return
                    with self.session_factory() as db:
                        submitted = RunRepository(db).submitted_answer_for_turn(run_id, prepared.turn_id)
                    if submitted is None:
                        if self._stop_if_stalled(
                            lease,
                            run_id,
                            state.answer_result,
                            state=state,
                            turn_count=turn_count,
                        ):
                            return
                        continue
                    result = submitted
                    state.answer_result = result

                completion_context = self._completion_context(
                    run_id, context=None if result.submitted_answer is not None else prepared.context,
                )
                decision = self.completion.evaluate(
                    context=completion_context,
                    model_result=result,
                    turn_count=turn_count,
                    max_turns=self.definition.limits.max_turns,
                )
                if decision.kind in {CompletionKind.CONTINUE, CompletionKind.REPAIR}:
                    self._record_continuation(
                        lease, run_id, decision, finalizing=state.finalizing,
                    )
                    if self._stop_if_stalled(
                        lease,
                        run_id,
                        state.answer_result,
                        state=state,
                        turn_count=turn_count,
                        context=completion_context,
                    ):
                        return
                    if decision.kind is CompletionKind.REPAIR:
                        state.control.record_repair()
                    continue
                if decision.kind is CompletionKind.FAIL:
                    if self._complete_for_limit(
                        lease, run_id, result,
                        code=CompletionLimitationCode.TURN_BUDGET_REACHED,
                    ):
                        return
                    self._fail(lease, run_id, "AGENT_INCOMPLETE", decision.reason)
                    return
                if self._complete(
                    lease,
                    run_id,
                    result,
                    disposition=CompletionDisposition.COMPLETE,
                    limitation_codes=[],
                    evidence_artifact_ids=decision.evidence_artifact_ids,
                ):
                    return
                continue
            if not self._complete_for_limit(
                lease,
                run_id,
                state.answer_result,
                code=CompletionLimitationCode.TURN_BUDGET_REACHED,
            ):
                self._fail(lease, run_id, "AGENT_TURN_BUDGET", "分析已达到轮次上限。")
        except RunCancellationRequested:
            self._cancelled(lease, run_id)
        except RunLeaseLost:
            # The replacement worker owns all further durable transitions. The
            # old worker only closes its transient stream and exits.
            return
        except ContextBudgetExceeded:
            error = fixed_error_detail("AGENT_CONTEXT_BUDGET_EXCEEDED")
            self._fail(lease, run_id, error["code"], error["message"])
        except RunControlError as exc:
            limitation = {
                "AGENT_TOKEN_BUDGET": CompletionLimitationCode.TOKEN_BUDGET_REACHED,
                "AGENT_COST_BUDGET": CompletionLimitationCode.COST_BUDGET_REACHED,
                "AGENT_DEADLINE_EXCEEDED": CompletionLimitationCode.DEADLINE_REACHED,
                "AGENT_PROVIDER_RETRY_BUDGET": CompletionLimitationCode.PROVIDER_LIMIT,
                "AGENT_REPAIR_BUDGET": CompletionLimitationCode.INSUFFICIENT_EVIDENCE,
            }.get(exc.code)
            if limitation is None or not self._complete_for_limit(
                lease,
                run_id,
                state.answer_result if state is not None else ModelTurnResult(),
                code=limitation,
            ):
                self._fail(lease, run_id, exc.code, exc.message)
        except Exception:
            self.live_stream.close_run(run_id)
            raise
        finally:
            self.tool_executor.release_scope(run_id)
            self.live_stream.close_run(run_id)

    def _initialize_execution(
        self,
        *,
        lease: SessionLease,
        run_id: str,
        lease_lost: Event | None,
    ) -> _ExecutionState:
        with self.session_factory() as db:
            RunRepository(db).recover_interrupted_turns(lease=lease, run_id=run_id)
            ToolInvocationRepository(db).recover_interrupted(lease=lease, run_id=run_id)
            db.commit()

        with self.session_factory() as db:
            run = RunRepository(db).get(run_id)
            tool_count = self.tool_dispatcher.tool_budget_usage(db, run_id)
            completed_turn_count = int(
                db.scalar(
                    select(func.count())
                    .select_from(AgentTurn)
                    .where(AgentTurn.run_id == run_id)
                )
                or 0
            )
            answer_result = RunRepository(db).latest_completed_answer(run_id)
            run_result = load_object(str(run.result_json or "{}"))
            focus = run_result.get("focus")
            finalizing = isinstance(focus, dict) and focus.get("kind") == "synthesize"
            provider_settings = ProviderSettings.from_run(run)
            if provider_settings.provider not in SUPPORTED_PROVIDERS:
                detail = fixed_error_detail("MODEL_PROVIDER_UNSUPPORTED")
                raise RunControlError(detail["code"], detail["message"])
            control = LeaseAwareRunControl(
                run=run,
                limits=self.definition.limits,
                cancellation_probe=lambda: self._cancellation_requested(run_id),
                lease_lost_probe=lease_lost.is_set if lease_lost is not None else None,
            )

        return _ExecutionState(
            control=control,
            provider_settings=provider_settings,
            pricing=self.pricing_resolver(provider_settings),
            tool_count=tool_count,
            completed_turn_count=completed_turn_count,
            finalizing=finalizing,
            answer_result=answer_result,
        )

    def _execute_pending_invocations(
        self,
        lease: SessionLease,
        run_id: str,
        state: _ExecutionState,
    ) -> None:
        for invocation in self.tool_dispatcher.pending_invocations(run_id):
            state.control.checkpoint()
            provider_output = self.tool_dispatcher.execute_requested(
                lease,
                invocation,
                control=state.control,
            )
            if provider_output is not None:
                state.transient_tool_outputs[provider_output.call_id] = (
                    provider_output.output
                )

    def _run_model_turn(
        self,
        *,
        lease: SessionLease,
        run_id: str,
        prepared: _PreparedTurn,
        state: _ExecutionState,
    ) -> ModelTurnResult | None:
        try:
            adapter = self.model_factory(prepared.provider_settings)
            state.control.checkpoint()
            from engine.agent.model_media import materialize_model_media
            messages = materialize_model_media(prepared.messages,
                read=lambda ref: self._read_model_media(lease.session_id, run_id, ref),
                check_cancelled=state.control.checkpoint)
            result = TurnStreamAssembler().consume(
                self.turn_recorder.publish(
                    lease=lease,
                    run_id=run_id,
                    turn_id=prepared.turn_id,
                    control=state.control,
                    items=adapter.stream(
                        messages=messages,
                        tools=prepared.provider_tools,
                        stream_timeouts=self._model_stream_timeouts(state),
                        cancellation_probe=state.control.is_cancel_requested,
                    ),
                )
            )
            result = result.model_copy(update={"turn_id": prepared.turn_id})
        except (LlmConfigurationError, LlmEndpointPolicyError) as exc:
            detail = fixed_error_detail(exc.code)
            with self.session_factory() as db:
                RunRepository(db).settle_turn(
                    lease=lease,
                    turn_id=prepared.turn_id,
                    result=ModelTurnResult(),
                    error_code=detail["code"],
                    error_message=detail["message"],
                )
                db.commit()
            raise RunControlError(detail["code"], detail["message"]) from exc
        except TurnStreamCancelled as exc:
            state.control.checkpoint()
            raise RunCancellationRequested() from exc
        except TurnStreamError as exc:
            failed_result = ModelTurnResult(usage=exc.usage, termination=TurnTermination.FAILED)
            failed_charge = None
            failed_budget_error = None
            if exc.usage:
                try:
                    failed_charge = state.control.charge_usage(exc.usage, pricing=state.pricing)
                except RunControlError as budget_exc:
                    failed_budget_error = budget_exc
                    failed_charge = self._fallback_usage_charge(failed_result, state.pricing)
            with self.session_factory() as db:
                RunRepository(db).settle_turn(
                    lease=lease,
                    turn_id=prepared.turn_id,
                    result=failed_result,
                    error_code=exc.code,
                    error_message=str(exc),
                    input_tokens=failed_charge.input_tokens if failed_charge else 0,
                    output_tokens=failed_charge.output_tokens if failed_charge else 0,
                    total_tokens=failed_charge.total_tokens if failed_charge else 0,
                    cost_usd=failed_charge.cost_usd if failed_charge else 0.0,
                )
                db.commit()
            if failed_budget_error is not None:
                raise failed_budget_error
            if exc.retryable is False:
                raise RunControlError(exc.code, str(exc)) from exc
            state.control.record_provider_failure()
            state.control.wait_for_provider_retry(exc.retry_after_seconds)
            return None

        state.answer_result = result
        budget_error: RunControlError | None = None
        try:
            charge = state.control.charge_usage(result.usage, pricing=state.pricing)
        except RunControlError as exc:
            budget_error = exc
            charge = self._fallback_usage_charge(result, state.pricing)

        with self.session_factory() as db:
            RunRepository(db).settle_turn(
                lease=lease,
                turn_id=prepared.turn_id,
                result=result,
                input_tokens=charge.input_tokens,
                output_tokens=charge.output_tokens,
                total_tokens=charge.total_tokens,
                cost_usd=charge.cost_usd,
            )
            db.commit()
        if budget_error is not None:
            raise budget_error
        return result

    def _read_model_media(self, session_id: str, run_id: str, ref: "ToolMediaReference") -> tuple[bytes, str]:
        from engine.agent.model_media import MAX_MODEL_IMAGE_BYTES
        from engine.agent.repositories.artifact import ArtifactRepository
        from engine.representation import (
            ArtifactRepresentationContext, ArtifactRepresentationError, ArtifactRepresentationRequest,
            ArtifactRepresentationStream, execute_artifact_representation,
        )
        with self.session_factory() as db:
            repository = ArtifactRepository(db, resource_discovery=self.resource_discovery)
            def load(artifact_id: str) -> Artifact | None:
                return repository.available_artifact(session_id=session_id, current_run_id=run_id, artifact_id=artifact_id)
            artifact = load(ref.artifact_id)
            resolver = self.artifact_representation_provider_resolver
            provider = resolver(artifact.type, ref.representation_type) if artifact is not None and resolver else None
            if artifact is None or provider is None:
                raise ArtifactRepresentationError("SOURCE_UNAVAILABLE", "Image source is unavailable in this Run.", status_code=409)
            operation = provider.describe(artifact).operation(ref.operation)
            if operation is None or operation.purpose != "model_media":
                raise ArtifactRepresentationError("UNSUPPORTED_REPRESENTATION", "This operation is not a model image.", status_code=409)
            _, stream = execute_artifact_representation(artifact=artifact, representation_type=ref.representation_type,
                request=ArtifactRepresentationRequest(operation=ref.operation), provider=provider,
                context=ArtifactRepresentationContext(artifact_loader=load), expected_kind="stream")
            assert isinstance(stream, ArtifactRepresentationStream)
            image = bytearray()
            try:
                for chunk in stream.chunks:
                    if not isinstance(chunk, bytes) or len(image) + len(chunk) > MAX_MODEL_IMAGE_BYTES:
                        raise ArtifactRepresentationError("INVALID_REQUEST", "Image exceeds model media budget.")
                    image.extend(chunk)
            finally:
                close = getattr(stream.chunks, "close", None)
                if callable(close):
                    close()
            return bytes(image), stream.media_type

    @staticmethod
    def _model_stream_timeouts(state: _ExecutionState) -> ModelStreamTimeouts:
        limits = state.control.limits
        remaining = state.control.remaining_seconds()
        turn_seconds = min(float(limits.model_turn_timeout_seconds), remaining)
        return ModelStreamTimeouts(
            turn_seconds=turn_seconds,
            request_seconds=min(
                float(limits.model_request_timeout_seconds),
                turn_seconds,
            ),
            first_event_seconds=min(
                float(limits.model_first_event_timeout_seconds),
                turn_seconds,
            ),
            idle_seconds=min(
                float(limits.model_stream_idle_timeout_seconds),
                turn_seconds,
            ),
        )

    @staticmethod
    def _fallback_usage_charge(
        result: ModelTurnResult,
        pricing: ModelPricing | None,
    ) -> UsageCharge:
        input_tokens = max(
            0,
            int(
                result.usage.get(
                    "prompt_tokens",
                    result.usage.get("input_tokens", 0),
                )
                or 0
            ),
        )
        output_tokens = max(
            0,
            int(
                result.usage.get(
                    "completion_tokens",
                    result.usage.get("output_tokens", 0),
                )
                or 0
            ),
        )
        total_tokens = max(
            0,
            int(result.usage.get("total_tokens", input_tokens + output_tokens) or 0),
        )
        return UsageCharge(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            cost_usd=(
                pricing.charge(
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                )
                if pricing is not None
                else 0.0
            ),
        )

    def _dispatch_tool_calls(
        self,
        *,
        lease: SessionLease,
        run_id: str,
        prepared: _PreparedTurn,
        result: ModelTurnResult,
        state: _ExecutionState,
    ) -> bool:
        if result.tool_calls:
            self.turn_recorder.set_phase(lease, run_id, RunPhase.EXECUTING_TOOL)
        planned_calls: list[_PlannedToolCall] = []
        next_tool_count = state.tool_count
        next_stopper: ToolDispatchOutcome | None = None
        budget_reached = False

        def _counts_toward_budget(frozen_tool: Any | None) -> bool:
            return frozen_tool is not None and frozen_tool.kind != "control"

        for call_index, call in enumerate(result.tool_calls):
            state.control.checkpoint()
            try:
                frozen_tool = prepared.tools.require(call.name)
            except KeyError:
                # Admission owns unavailable-tool rejection and returns a durable,
                # model-visible observation.  Do not let budget classification turn
                # a provider-authored call outside this Turn's frozen contract into
                # a Run-level infrastructure failure.
                frozen_tool = None

            counts_toward_budget = _counts_toward_budget(frozen_tool)
            if (
                counts_toward_budget
                and next_tool_count >= self.definition.limits.max_tool_invocations
            ):
                budget_reached = True
                break
            if counts_toward_budget:
                next_tool_count += 1

            dispatch = self.tool_dispatcher.request(
                lease=lease,
                run_id=run_id,
                turn_id=prepared.turn_id,
                call=call,
                materialization=prepared.tools,
                control=state.control,
                release_on_stopper=False,
            )
            if dispatch.provider_output is not None:
                state.transient_tool_outputs[
                    dispatch.provider_output.call_id
                ] = dispatch.provider_output.output
            if dispatch.outcome is not ToolDispatchOutcome.REQUESTED:
                if dispatch.outcome in {
                    ToolDispatchOutcome.WAITING_APPROVAL,
                    ToolDispatchOutcome.WAITING_INPUT,
                }:
                    next_stopper = dispatch.outcome
                continue
            if dispatch.invocation is None:
                raise RuntimeError("Requested invocation is missing its identity")
            planned_calls.append(
                _PlannedToolCall(
                    call=call,
                    invocation=dispatch.invocation,
                    frozen_tool=frozen_tool,
                    counts_toward_budget=counts_toward_budget,
                    provider_call_index=call_index,
                )
            )

        if next_stopper is not None:
            # A Turn's calls are all durably admitted before it waits. Nothing
            # executes while any approval/input stopper is unresolved, so resume
            # uses the canonical invocation set rather than a partial transcript.
            with self.session_factory() as db:
                SessionRepository(db).release(lease=lease)
                db.commit()
            state.tool_count = next_tool_count
            return True

        if not planned_calls:
            if budget_reached:
                if not self._complete_for_limit(
                    lease,
                    run_id,
                    state.answer_result,
                    code=CompletionLimitationCode.TOOL_BUDGET_REACHED,
                ):
                    self._fail(
                        lease,
                        run_id,
                        "AGENT_TOOL_BUDGET",
                        "工具调用已达到本次分析上限。",
                    )
                return True
            return next_stopper is not None

        batches: list[list[_PlannedToolCall]] = []
        current_batch: list[_PlannedToolCall] = []
        for entry in planned_calls:
            if (
                entry.frozen_tool is None
                or str(entry.frozen_tool.execution.get("concurrency") or "sequential")
                != "parallel_safe"
            ):
                if current_batch:
                    batches.append(current_batch)
                    current_batch = []
                batches.append([entry])
            else:
                current_batch.append(entry)
        if current_batch:
            batches.append(current_batch)

        for batch in batches:
            if len(batch) > 1:
                def run_parallel_entry(invocation: Any) -> Any:
                    return self.tool_dispatcher.execute_requested_unsettled(
                        lease,
                        invocation,
                        control=state.control,
                    )

                completed_attempts = self.tool_executor.execute_batch(
                    tasks=[
                        ToolExecutionTask(
                            operation=partial(run_parallel_entry, entry.invocation)
                        )
                        for entry in batch
                    ],
                    max_parallel=len(batch),
                )
            else:
                completed_attempts = [
                    self.tool_dispatcher.execute_requested_unsettled(
                        lease,
                        batch[0].invocation,
                        control=state.control,
                    )
                ]
            # Tool execution may finish in any order. Settlement is intentionally
            # serial and follows provider call order, so Observation.sequence has
            # one deterministic owner and never races on SQLite's unique key.
            for entry, completed in zip(batch, completed_attempts):
                if completed is not None:
                    output = self.tool_dispatcher.settle_executed(
                        lease,
                        entry.invocation,
                        completed,
                        control=state.control,
                    )
                    state.transient_tool_outputs[output.call_id] = output.output
        state.tool_count = max(state.tool_count, next_tool_count)

        if budget_reached:
            if not self._complete_for_limit(
                lease,
                run_id,
                state.answer_result,
                code=CompletionLimitationCode.TOOL_BUDGET_REACHED,
            ):
                self._fail(
                    lease,
                    run_id,
                    "AGENT_TOOL_BUDGET",
                    "工具调用已达到本次分析上限。",
                )
            return True

        return next_stopper is not None

    def _record_continuation(
        self,
        lease: SessionLease,
        run_id: str,
        decision: CompletionDecision,
        *,
        finalizing: bool,
    ) -> None:
        with self.session_factory() as db:
            repository = RunRepository(db)
            repository.record_focus(
                lease=lease,
                run_id=run_id,
                kind="synthesize" if finalizing else decision.kind.value,
                reason=decision.reason,
                missing=decision.missing,
            )
            if decision.kind is CompletionKind.REPAIR:
                repository.record_repair(
                    lease=lease,
                    run_id=run_id,
                    reason=decision.reason,
                    missing=decision.missing,
                )
            db.commit()

    def close(self) -> None:
        if self._owns_tool_executor:
            self.tool_executor.close(wait=False)

    def _prepare_turn(
        self,
        lease: SessionLease,
        run_id: str,
        *,
        finalizing: bool = False,
        tool_output_overrides: dict[str, str] | None = None,
    ) -> _PreparedTurn:
        with self.session_factory() as db:
            # Steer inputs become durable Run-scoped messages at this boundary.
            # ContextAssembler reads the consumed inputs from the same transaction,
            # so queued inputs belonging to later Runs cannot leak into this Turn.
            SessionRepository(db).consume_steering_inputs(lease=lease, run_id=run_id)
            run = RunRepository(db).get(run_id)
            settings = ProviderSettings.from_run(run)
            context = ContextAssembler(
                db,
                contributors=self.context_contributors,
                resource_providers=self.resource_providers,
                resource_discovery=self.resource_discovery,
                artifact_representation_describer=self.artifact_representation_describer,
            ).build(run_id)
            state = RunWorkingStateAssembler(
                db,
                self.definition,
            ).build(run)
            groups = set(
                state.get("allowed_tool_groups") or self.definition.allowed_tool_groups
            )

            available_resource_kinds: set[str] = set()
            if run.input_id:
                input_row = db.get(AgentSessionInput, str(run.input_id))
                if input_row is not None and input_row.resource_refs_json is not None:
                    frozen_refs = load_resource_refs(str(input_row.resource_refs_json))
                    available_resource_kinds.update(r.kind for r in frozen_refs)
            available_resource_kinds.update(context.resource_directory_counts)

            tools = materialize_tools(
                self.registry,
                allowed_groups=(groups or None),
                allowed_names=(set(_FINALIZATION_TOOL_NAMES) if finalizing else None),
                execution_mode=self.definition.execution_mode,
                available_resource_kinds=frozenset(available_resource_kinds),
            )
            tool_schemas = project_tool_schemas(
                settings.provider,
                model_name=str(run.model_name or ""),
                tools=tools.provider_schemas(strict=self.strict_tool_inputs),
            )
            artifact_types = frozenset(
                artifact.type for artifact in context.selected_artifacts
            )
            active_guidance = materialize_capability_guidance(
                self.capability_guidance,
                resource_kinds=frozenset(available_resource_kinds),
                artifact_types=artifact_types,
                tools=tools,
                registry=self.registry,
            )
            prompt_limit = self.definition.limits.max_prompt_tokens
            model_limits = resolve_model_limits(settings.model_name)
            if model_limits is not None:
                prompt_limit = model_limits.prompt_limit(prompt_limit)
            prompt = None
            budget_exceeded: ContextBudgetExceeded | None = None
            try:
                prompt = self.prompts.assemble(
                    definition=self.definition,
                    context=context,
                    tool_schemas=tool_schemas,
                    tool_output_overrides=tool_output_overrides,
                    guidance=active_guidance,
                    max_prompt_tokens=prompt_limit,
                )
            except ContextBudgetExceeded as exc:
                budget_exceeded = exc

            needs_compaction = budget_exceeded is not None or bool(
                prompt is not None and prompt.budget.get("needs_macro_compaction")
            )
            can_compact = (
                len(context.response_batches) > RECENT_VERBATIM_TURNS
                or len(context.messages) > 4
                or (budget_exceeded is not None and len(context.response_batches) > 1)
            )
            if needs_compaction and can_compact:
                keep_recent = (
                    RECENT_VERBATIM_TURNS
                    if len(context.response_batches) > RECENT_VERBATIM_TURNS
                    else 1
                )
                target_watermark = (
                    context.response_batches[-keep_recent - 1].turn_id
                    if len(context.response_batches) > keep_recent
                    else None
                )
                already_compacted = (
                    context.compaction_summary is not None
                    and target_watermark is not None
                    and context.compaction_summary.compacted_through_turn_id == target_watermark
                )
                if not already_compacted or budget_exceeded is not None:
                    compaction_adapter = None
                    try:
                        compaction_adapter = self.model_factory(settings)
                    except Exception:
                        compaction_adapter = None
                    summary = self.compactor.compact(
                        context,
                        adapter=compaction_adapter,
                        model_name=str(run.model_name or ""),
                        keep_recent_turns=keep_recent,
                    )
                    RunRepository(db).save_session_compaction(
                        session_id=str(run.session_id),
                        compaction=summary.model_dump(mode="json"),
                    )
                    context = ContextAssembler(
                        db,
                        contributors=self.context_contributors,
                        resource_providers=self.resource_providers,
                        resource_discovery=self.resource_discovery,
                        artifact_representation_describer=self.artifact_representation_describer,
                    ).build(run_id)
                    prompt = self.prompts.assemble(
                        definition=self.definition,
                        context=context,
                        tool_schemas=tool_schemas,
                        tool_output_overrides=tool_output_overrides,
                        guidance=active_guidance,
                        max_prompt_tokens=prompt_limit,
                    )
            if prompt is None:
                assert budget_exceeded is not None
                raise budget_exceeded
            turn = SessionRepository(db).start_turn(
                lease=lease,
                run_id=run_id,
                agent_definition_version=self.definition.version,
                prompt_version=prompt.version,
                prompt_hash=prompt.hash,
                context_snapshot={
                    **context.model_dump(mode="json"),
                    "prompt_budget": prompt.budget,
                    "capability_guidance": prompt.guidance_materialization,
                },
                context_hash=context.hash,
                tool_materialization=tools.model_dump(mode="json"),
                tool_materialization_hash=tools.hash,
                provider=settings.provider,
                model_name=str(run.model_name or ""),
                phase=(RunPhase.FINALIZING if finalizing else RunPhase.WAITING_MODEL),
            )
            db.commit()
            return _PreparedTurn(
                turn_id=str(turn.id),
                context=context,
                messages=list(prompt.messages),
                tools=tools,
                provider_settings=settings,
                provider_tools=tool_schemas,
            )

    def _complete(
        self,
        lease: SessionLease,
        run_id: str,
        result: ModelTurnResult,
        *,
        disposition: CompletionDisposition,
        limitation_codes: list[CompletionLimitationCode],
        evidence_artifact_ids: list[str],
    ) -> bool:
        return self.terminalizer.complete(
            lease,
            run_id,
            result,
            disposition=disposition,
            limitation_codes=limitation_codes,
            evidence_artifact_ids=evidence_artifact_ids,
        )

    def _cancelled(self, lease: SessionLease, run_id: str) -> bool:
        return self.terminalizer.cancelled(lease, run_id)

    def _cancellation_requested(self, run_id: str) -> bool:
        with self.session_factory() as db:
            run = RunRepository(db).get(run_id)
            return bool(run.cancel_requested) or str(run.status) in {
                "cancelling",
                "cancelled",
            }

    def _should_enter_finalization(
        self,
        state: _ExecutionState,
        *,
        turn_count: int,
    ) -> bool:
        if state.finalizing:
            return False
        limits = self.definition.limits
        turn_reserve = limits.effective_finalization_turn_reserve
        tool_reserve = limits.effective_finalization_tool_reserve
        turn_boundary = (
            turn_reserve > 0 and turn_count >= limits.max_turns - turn_reserve + 1
        )
        tool_boundary = (
            tool_reserve > 0
            and state.tool_count >= limits.max_tool_invocations - tool_reserve
        )
        return turn_boundary or tool_boundary

    def _activate_finalization(
        self,
        lease: SessionLease,
        run_id: str,
        state: _ExecutionState,
        *,
        turns_remaining: int,
        reason: str,
        missing: list[str] | None = None,
    ) -> None:
        if state.finalizing:
            return
        with self.session_factory() as db:
            RunRepository(db).record_focus(
                lease=lease,
                run_id=run_id,
                kind="synthesize",
                reason=(
                    f"{reason} Remaining Turn budget: {max(0, turns_remaining)}. "
                    "Synthesize the existing observations into the complete answer. "
                    "New capability work is unavailable during finalization."
                ),
                missing=list(dict.fromkeys([*(missing or []), "final_answer"])),
            )
            db.commit()
        state.finalizing = True

    def _stop_if_stalled(
        self,
        lease: SessionLease,
        run_id: str,
        result: ModelTurnResult,
        *,
        state: _ExecutionState,
        turn_count: int,
        context: ContextSnapshot | None = None,
    ) -> bool:
        with self.session_factory() as db:
            guard = ProgressGuard(db)
            fingerprint = guard.fingerprint(run_id)
            repository = RunRepository(db)
            stalled_turns = repository.record_progress(
                lease=lease,
                run_id=run_id,
                fingerprint=fingerprint,
            )
            reached_limit = stalled_turns >= self.definition.limits.max_stalled_turns
            db.commit()
        if not reached_limit:
            return False
        snapshot = context if context is not None else self._completion_context(run_id)
        decision = self.completion.evaluate_bounded_partial(
            context=snapshot,
            model_result=result,
            reason="The run reached its no-progress limit with usable durable work.",
        )
        if decision.kind is CompletionKind.REPAIR or (
            decision.kind is CompletionKind.PARTIAL and decision.use_answer_candidate
        ):
            if not state.finalizing and turn_count < self.definition.limits.max_turns:
                self._activate_finalization(
                    lease,
                    run_id,
                    state,
                    turns_remaining=(self.definition.limits.max_turns - turn_count),
                    reason=(
                        "The Run stopped making progress. Use the remaining budget "
                        "once to synthesize the durable work already completed. "
                        + decision.reason
                    ),
                    missing=decision.missing,
                )
                return False
        if decision.kind is CompletionKind.PARTIAL:
            return self._complete(
                lease,
                run_id,
                result if decision.use_answer_candidate else ModelTurnResult(),
                disposition=CompletionDisposition.BOUNDED_PARTIAL,
                limitation_codes=[CompletionLimitationCode.NO_PROGRESS],
                evidence_artifact_ids=decision.evidence_artifact_ids,
            )
        else:
            delivery_failed = bool(snapshot.citable_artifact_ids) and (
                state.finalizing or "structured_evidence" in decision.missing
            )
            error = fixed_error_detail(
                "AGENT_DELIVERY_INCOMPLETE" if delivery_failed else "AGENT_NO_PROGRESS"
            )
            self._fail(
                lease,
                run_id,
                error["code"],
                error["message"],
            )
        return True

    def _complete_for_limit(
        self,
        lease: SessionLease,
        run_id: str,
        result: ModelTurnResult,
        *,
        code: CompletionLimitationCode,
    ) -> bool:
        # An admitted tool may have settled just before the limit ended this Turn.
        snapshot = self._completion_context(run_id)
        decision = self.completion.evaluate_bounded_partial(
            context=snapshot,
            model_result=result,
            reason=f"The run stopped at the {code.value} boundary with usable durable work.",
        )
        if decision.kind is not CompletionKind.PARTIAL:
            return False
        return self._complete(
            lease,
            run_id,
            result if decision.use_answer_candidate else ModelTurnResult(),
            disposition=CompletionDisposition.BOUNDED_PARTIAL,
            limitation_codes=[code],
            evidence_artifact_ids=decision.evidence_artifact_ids,
        )

    def _completion_context(
        self, run_id: str, *, context: ContextSnapshot | None = None,
    ) -> ContextSnapshot:
        with self.session_factory() as db:
            assembler = ContextAssembler(
                db,
                contributors=self.context_contributors,
                resource_providers=self.resource_providers,
                resource_discovery=self.resource_discovery,
                artifact_representation_describer=self.artifact_representation_describer,
            )
            return assembler.for_completion(context if context is not None else assembler.build(run_id))

    def _fail(self, lease: SessionLease, run_id: str, code: str, message: str) -> None:
        self.terminalizer.fail(lease, run_id, code, message)
