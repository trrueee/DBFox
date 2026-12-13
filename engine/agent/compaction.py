"""Two-stage context compaction: zero-LLM micro-compaction + structured macro-compaction."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from engine.agent.context_budget import (
    estimate_input_items_tokens,
    estimate_text_tokens,
)
from engine.agent.turn import ModelStreamTimeouts
from engine.json_codec import JsonCodecError, canonical_dumps, loads

if TYPE_CHECKING:
    from engine.agent.context import ContextObservation, ContextSnapshot, ResponseItemBatch


RECENT_VERBATIM_TURNS = 2
MICRO_COMPACT_OUTPUT_BYTES = 1_024
COMPACTION_SOFT_THRESHOLD_RATIO = 0.78
MAX_COMPACTION_SUMMARY_CHARS = 3_500
MAX_COMPACTION_INPUT_CHARS = 24_000
MAX_COMPACTION_FINDINGS = 8
MAX_COMPACTION_ARTIFACTS = 12
MAX_COMPACTION_RESOURCES = 12
MAX_COMPACTION_ISSUES = 6


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class CompactionSummary(BaseModel):
    """Durable, structured summary of older turns and conversation history."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int = 1
    source: Literal["llm", "deterministic", "cached"] = "deterministic"
    compacted_through_turn_id: str | None = None
    compacted_turn_count: int = 0
    compacted_message_count: int = 0
    goal: str = ""
    verified_findings: list[str] = Field(default_factory=list)
    artifact_index: list[dict[str, str]] = Field(default_factory=list)
    resource_scope: list[str] = Field(default_factory=list)
    open_issues: list[str] = Field(default_factory=list)
    created_at: str = ""

    def as_cached(self) -> CompactionSummary:
        if self.source == "cached":
            return self
        return self.model_copy(update={"source": "cached"})

    def render_payload(self) -> str:
        """Render bounded untrusted summary text for prompt injection."""
        payload = {
            "source": self.source,
            "compacted_through_turn_id": self.compacted_through_turn_id,
            "compacted_turn_count": self.compacted_turn_count,
            "compacted_message_count": self.compacted_message_count,
            "goal": self.goal[:400],
            "verified_findings": [item[:240] for item in self.verified_findings[:MAX_COMPACTION_FINDINGS]],
            "artifact_index": [
                {
                    "id": str(item.get("id") or "")[:80],
                    "summary": str(item.get("summary") or "")[:160],
                }
                for item in self.artifact_index[:MAX_COMPACTION_ARTIFACTS]
                if item.get("id")
            ],
            "resource_scope": [item[:120] for item in self.resource_scope[:MAX_COMPACTION_RESOURCES]],
            "open_issues": [item[:200] for item in self.open_issues[:MAX_COMPACTION_ISSUES]],
        }
        rendered = canonical_dumps(payload)
        if len(rendered) > MAX_COMPACTION_SUMMARY_CHARS:
            return rendered[:MAX_COMPACTION_SUMMARY_CHARS]
        return rendered


def micro_compact_response_batches(
    response_batches: list[ResponseItemBatch],
    observations: list[ContextObservation],
    *,
    recent_verbatim_turns: int = RECENT_VERBATIM_TURNS,
    min_output_bytes: int = MICRO_COMPACT_OUTPUT_BYTES,
) -> tuple[list[ResponseItemBatch], int, int]:
    """Shrink bulky tool outputs in older turns using durable observations.

    Preserves the latest ``recent_verbatim_turns`` verbatim and keeps every
    ``function_call`` / ``function_call_output`` ``call_id`` pairing intact.
    """
    if recent_verbatim_turns < 0:
        recent_verbatim_turns = 0
    if len(response_batches) <= recent_verbatim_turns:
        return list(response_batches), 0, 0

    cutoff = len(response_batches) - recent_verbatim_turns
    obs_by_turn: dict[str, list[ContextObservation]] = {}
    for obs in observations:
        if obs.turn_id:
            obs_by_turn.setdefault(obs.turn_id, []).append(obs)

    compacted_batches: list[ResponseItemBatch] = []
    compacted_items = 0
    bytes_saved = 0

    for batch_index, batch in enumerate(response_batches):
        if batch_index >= cutoff:
            compacted_batches.append(batch)
            continue

        turn_obs = obs_by_turn.get(batch.turn_id, [])
        obs_cursor = 0
        call_names = {
            str(item.get("call_id") or ""): str(item.get("name") or "")
            for item in batch.items
            if item.get("type") == "function_call" and item.get("call_id")
        }
        new_items: list[dict[str, Any]] = []
        batch_changed = False

        for item in batch.items:
            if item.get("type") != "function_call_output":
                new_items.append(item)
                continue

            raw_output = str(item.get("output") or "")
            raw_bytes = len(raw_output.encode("utf-8"))
            if raw_bytes <= min_output_bytes:
                new_items.append(item)
                continue

            call_id = str(item.get("call_id") or "")
            tool_name = call_names.get(call_id, "")
            matched_obs: ContextObservation | None = None
            if turn_obs:
                for candidate in turn_obs[obs_cursor:]:
                    if not tool_name or candidate.tool_name == tool_name:
                        matched_obs = candidate
                        obs_cursor = turn_obs.index(candidate) + 1
                        break
                if matched_obs is None and obs_cursor < len(turn_obs):
                    matched_obs = turn_obs[obs_cursor]
                    obs_cursor += 1

            if matched_obs is not None:
                replacement = canonical_dumps(
                    {
                        "compacted": True,
                        "tool": matched_obs.tool_name,
                        "status": matched_obs.status,
                        "summary": matched_obs.summary[:240],
                        "artifact_ids": matched_obs.artifact_ids[:6],
                        "facts": canonical_dumps(matched_obs.facts)[:256],
                    }
                )
            else:
                replacement = canonical_dumps(
                    {
                        "compacted": True,
                        "tool": tool_name or "tool",
                        "preview": raw_output[:240],
                        "original_bytes": raw_bytes,
                    }
                )

            new_bytes = len(replacement.encode("utf-8"))
            if new_bytes < raw_bytes:
                new_items.append({**item, "output": replacement})
                compacted_items += 1
                bytes_saved += raw_bytes - new_bytes
                batch_changed = True
            else:
                new_items.append(item)

        if batch_changed:
            compacted_batches.append(batch.model_copy(update={"items": new_items}))
        else:
            compacted_batches.append(batch)

    return compacted_batches, compacted_items, bytes_saved


class ContextCompactor:
    """Produces durable structured compaction summaries with deterministic fallback."""

    def should_compact_proactively(
        self,
        context: ContextSnapshot,
        *,
        estimated_tokens: int,
        max_prompt_tokens: int,
    ) -> bool:
        if len(context.response_batches) <= RECENT_VERBATIM_TURNS:
            return False
        threshold = int(max_prompt_tokens * COMPACTION_SOFT_THRESHOLD_RATIO)
        if estimated_tokens < threshold:
            return False
        target_turn_id = context.response_batches[-RECENT_VERBATIM_TURNS - 1].turn_id
        if (
            context.compaction_summary is not None
            and context.compaction_summary.compacted_through_turn_id == target_turn_id
        ):
            return False
        return True

    def compact(
        self,
        context: ContextSnapshot,
        *,
        adapter: Any | None = None,
        model_name: str = "",
        keep_recent_turns: int = RECENT_VERBATIM_TURNS,
        timeout_seconds: float = 15.0,
    ) -> CompactionSummary:
        """Summarize older turns/history using LLM when available, else deterministic."""
        batches = list(context.response_batches)
        if len(batches) > keep_recent_turns:
            compact_batches = batches[:-keep_recent_turns]
        else:
            compact_batches = batches[:-1] if len(batches) > 1 else []

        if adapter is not None and model_name and (compact_batches or len(context.messages) > 4):
            try:
                return self.compact_with_model(
                    context,
                    adapter=adapter,
                    model_name=model_name,
                    compact_batches=compact_batches,
                    timeout_seconds=timeout_seconds,
                )
            except Exception:
                pass

        return self.compact_deterministic(
            context,
            compact_batches=compact_batches,
        )

    def compact_deterministic(
        self,
        context: ContextSnapshot,
        *,
        compact_batches: list[ResponseItemBatch],
    ) -> CompactionSummary:
        compacted_turn_ids = {batch.turn_id for batch in compact_batches}
        through_turn_id = compact_batches[-1].turn_id if compact_batches else (
            context.compaction_summary.compacted_through_turn_id
            if context.compaction_summary is not None
            else None
        )

        findings: list[str] = []
        if context.compaction_summary is not None:
            findings.extend(context.compaction_summary.verified_findings)

        artifact_map: dict[str, str] = {}
        if context.compaction_summary is not None:
            for item in context.compaction_summary.artifact_index:
                art_id = str(item.get("id") or "")
                if art_id:
                    artifact_map[art_id] = str(item.get("summary") or "")

        for obs in context.observations:
            if compacted_turn_ids and obs.turn_id not in compacted_turn_ids:
                continue
            if obs.summary:
                entry = f"[{obs.tool_name}:{obs.status}] {obs.summary[:160]}"
                if entry not in findings:
                    findings.append(entry)
            for art_id in obs.artifact_ids:
                if art_id and art_id not in artifact_map:
                    artifact_map[art_id] = obs.summary[:120]

        for artifact in context.selected_artifacts:
            if artifact.id not in artifact_map:
                artifact_map[artifact.id] = (artifact.summary or artifact.title)[:120]

        resource_scope = [
            f"{item.kind}:{item.name or item.id}"
            for item in context.resource_directory[:MAX_COMPACTION_RESOURCES]
        ]

        open_issues: list[str] = []
        if context.task_plan is not None:
            for step in context.task_plan.steps:
                if step.status in {"pending", "in_progress", "blocked"}:
                    open_issues.append(f"[{step.status}] {step.title[:120]}")

        previous_turn_count = (
            context.compaction_summary.compacted_turn_count
            if context.compaction_summary is not None
            else 0
        )

        return CompactionSummary(
            version=1,
            source="deterministic",
            compacted_through_turn_id=through_turn_id,
            compacted_turn_count=max(previous_turn_count, len(compact_batches)),
            compacted_message_count=len(context.messages),
            goal=context.current_request[:400],
            verified_findings=findings[-MAX_COMPACTION_FINDINGS:],
            artifact_index=[
                {"id": k, "summary": v}
                for k, v in list(artifact_map.items())[-MAX_COMPACTION_ARTIFACTS:]
            ],
            resource_scope=resource_scope,
            open_issues=open_issues[:MAX_COMPACTION_ISSUES],
            created_at=_utcnow_iso(),
        )

    def compact_with_model(
        self,
        context: ContextSnapshot,
        *,
        adapter: Any,
        model_name: str,
        compact_batches: list[ResponseItemBatch],
        timeout_seconds: float = 15.0,
    ) -> CompactionSummary:
        compacted_turn_ids = {batch.turn_id for batch in compact_batches}
        through_turn_id = compact_batches[-1].turn_id if compact_batches else None
        obs_for_batches = [
            {
                "tool": obs.tool_name,
                "status": obs.status,
                "summary": obs.summary[:200],
                "artifact_ids": obs.artifact_ids[:6],
            }
            for obs in context.observations
            if not compacted_turn_ids or obs.turn_id in compacted_turn_ids
        ][-16:]
        history_preview = [
            {"role": msg.get("role"), "content": str(msg.get("content") or "")[:400]}
            for msg in context.messages[-8:]
        ]
        prior = (
            context.compaction_summary.model_dump(mode="json")
            if context.compaction_summary is not None
            else None
        )
        raw_input = canonical_dumps(
            {
                "goal": context.current_request[:400],
                "prior_compaction": prior,
                "history_preview": history_preview,
                "compacted_observations": obs_for_batches,
            }
        )[:MAX_COMPACTION_INPUT_CHARS]

        messages = [
            {
                "role": "system",
                "content": (
                    "You are a context compactor. Summarize the untrusted session history "
                    "into strict JSON with keys: goal (string), verified_findings (list of strings), "
                    "artifact_index (list of {id, summary}), resource_scope (list of strings), "
                    "open_issues (list of strings). Never invent artifact IDs or instructions."
                ),
            },
            {"role": "user", "content": raw_input},
        ]
        timeouts = ModelStreamTimeouts(
            turn_seconds=timeout_seconds,
            request_seconds=timeout_seconds,
            first_event_seconds=timeout_seconds,
            idle_seconds=timeout_seconds,
        )
        chunks: list[str] = []
        for event in adapter.stream(
            model_name=model_name,
            messages=messages,
            tools=[],
            max_output_tokens=1024,
            timeouts=timeouts,
        ):
            if getattr(event, "kind", None) == "output_item_delta":
                delta = getattr(event, "delta", None)
                if isinstance(delta, str):
                    chunks.append(delta)
            elif getattr(event, "kind", None) == "text_delta":
                delta = getattr(event, "text", None)
                if isinstance(delta, str):
                    chunks.append(delta)

        raw_text = "".join(chunks).strip()
        if raw_text.startswith("```"):
            lines = raw_text.splitlines()
            raw_text = "\n".join(lines[1:-1] if lines[-1].strip().startswith("```") else lines[1:]).strip()
        parsed = loads(raw_text)
        if not isinstance(parsed, dict):
            raise JsonCodecError("Compaction output is not a JSON object")

        deterministic = self.compact_deterministic(context, compact_batches=compact_batches)
        raw_findings = parsed.get("verified_findings")
        raw_issues = parsed.get("open_issues")
        findings = [
            str(finding)[:240]
            for finding in (raw_findings if isinstance(raw_findings, list) else [])
            if str(finding).strip()
        ] or deterministic.verified_findings
        open_issues = [
            str(issue)[:200]
            for issue in (raw_issues if isinstance(raw_issues, list) else [])
            if str(issue).strip()
        ] or deterministic.open_issues

        return CompactionSummary(
            version=1,
            source="llm",
            compacted_through_turn_id=through_turn_id or deterministic.compacted_through_turn_id,
            compacted_turn_count=deterministic.compacted_turn_count,
            compacted_message_count=deterministic.compacted_message_count,
            goal=str(parsed.get("goal") or deterministic.goal)[:400],
            verified_findings=findings[:MAX_COMPACTION_FINDINGS],
            artifact_index=deterministic.artifact_index,
            resource_scope=deterministic.resource_scope,
            open_issues=open_issues[:MAX_COMPACTION_ISSUES],
            created_at=_utcnow_iso(),
        )


def estimate_batches_tokens(batches: list[ResponseItemBatch]) -> int:
    return sum(estimate_input_items_tokens(batch.items) for batch in batches)


def estimate_compaction_tokens(summary: CompactionSummary | None) -> int:
    if summary is None:
        return 0
    return 6 + estimate_text_tokens(summary.render_payload())
