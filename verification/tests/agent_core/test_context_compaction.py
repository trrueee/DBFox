"""Tests for two-stage context micro-compaction and durable macro-compaction."""

from __future__ import annotations

import json
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from engine.agent.compaction import (
    CompactionSummary,
    ContextCompactor,
    micro_compact_response_batches,
)
from engine.agent.context import (
    ContextArtifact,
    ContextAssembler,
    ContextObservation,
    ContextSnapshot,
    ResponseItemBatch,
)
from engine.agent.definition import AgentDefinition
from engine.agent.prompt import PromptAssembler
from engine.agent.repositories.run import RunRepository
from engine.agent.repositories.session import SessionRepository
from engine.agent.run import RunLimits
from engine.db import Base
from engine.models import Project


def _make_session_factory():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


def _sample_batches(count: int, *, output_chars: int = 2_000) -> list[ResponseItemBatch]:
    return [
        ResponseItemBatch(
            turn_id=f"turn-{idx}",
            items=[
                {
                    "type": "function_call",
                    "call_id": f"call-{idx}",
                    "name": "sql_execute_readonly",
                    "arguments": "{}",
                },
                {
                    "type": "function_call_output",
                    "call_id": f"call-{idx}",
                    "output": f"row-data-{idx}-" + ("x" * output_chars),
                },
            ],
        )
        for idx in range(count)
    ]


def _sample_observations(count: int) -> list[ContextObservation]:
    return [
        ContextObservation(
            id=f"obs-{idx}",
            turn_id=f"turn-{idx}",
            tool_name="sql_execute_readonly",
            status="succeeded",
            summary=f"Query {idx} returned 42 rows",
            artifact_ids=[f"artifact_res_{idx}"],
            facts={"row_count": 42},
        )
        for idx in range(count)
    ]


def test_micro_compaction_preserves_recent_turns_and_call_ids() -> None:
    batches = _sample_batches(4, output_chars=2_500)
    observations = _sample_observations(4)

    compacted, item_count, bytes_saved = micro_compact_response_batches(
        batches,
        observations,
        recent_verbatim_turns=2,
        min_output_bytes=512,
    )

    assert item_count == 2
    assert bytes_saved > 3_000
    assert len(compacted) == 4
    # Older turns (0, 1) are micro-compacted using observation summaries & artifact_ids.
    for idx in (0, 1):
        out_item = compacted[idx].items[1]
        assert out_item["call_id"] == f"call-{idx}"
        payload = json.loads(out_item["output"])
        assert payload["compacted"] is True
        assert payload["artifact_ids"] == [f"artifact_res_{idx}"]
        assert f"Query {idx}" in payload["summary"]
    # Recent turns (2, 3) stay verbatim.
    for idx in (2, 3):
        assert compacted[idx].items[1]["output"].startswith(f"row-data-{idx}-")


def test_prompt_assembler_uses_micro_compaction_before_dropping_batches() -> None:
    snapshot = ContextSnapshot(
        session_id="s1",
        run_id="r1",
        context_epoch=0,
        current_request="Summarize all query results",
        messages=[],
        response_batches=_sample_batches(4, output_chars=2_500),
        observations=_sample_observations(4),
        sources=[],
        hash="h1",
    )

    bundle = PromptAssembler().assemble(
        definition=AgentDefinition(limits=RunLimits(max_prompt_tokens=6_000)),
        context=snapshot,
    )

    assert bundle.budget["micro_compacted_items"] == 2
    assert bundle.budget["micro_compacted_bytes_saved"] > 3_000
    assert bundle.budget["omitted_response_batches"] == 0
    assert bundle.budget["estimated_prompt_tokens"] <= 6_000


def test_macro_compactor_llm_and_deterministic_fallback() -> None:
    snapshot = ContextSnapshot(
        session_id="s1",
        run_id="r1",
        context_epoch=0,
        current_request="Analyze Q4 revenue",
        messages=[{"role": "user", "content": "Check orders table"}],
        response_batches=_sample_batches(4, output_chars=400),
        observations=_sample_observations(4),
        selected_artifacts=[
            ContextArtifact(id="artifact_res_0", type="dbfox.result", title="Orders")
        ],
        sources=[],
        hash="h2",
    )

    class _GoodAdapter:
        def stream(self, **_kwargs):
            yield SimpleNamespace(
                kind="text_delta",
                text=json.dumps(
                    {
                        "goal": "Analyze Q4 revenue",
                        "verified_findings": ["Orders table has 42 rows"],
                        "open_issues": ["Compare against target"],
                    }
                ),
            )

    llm_summary = ContextCompactor().compact(
        snapshot,
        adapter=_GoodAdapter(),
        model_name="gpt-4o",
    )
    assert llm_summary.source == "llm"
    assert llm_summary.compacted_through_turn_id == "turn-1"
    assert llm_summary.verified_findings == ["Orders table has 42 rows"]

    class _BrokenAdapter:
        def stream(self, **_kwargs):
            raise RuntimeError("timeout")

    fallback_summary = ContextCompactor().compact(
        snapshot,
        adapter=_BrokenAdapter(),
        model_name="gpt-4o",
    )
    assert fallback_summary.source == "deterministic"
    assert fallback_summary.compacted_through_turn_id == "turn-1"
    assert any("artifact_res_0" == item["id"] for item in fallback_summary.artifact_index)


def test_compaction_summary_persists_and_injects_as_untrusted_user_context() -> None:
    session_factory = _make_session_factory()
    with session_factory() as db:
        db.add(Project(id="proj-1", name="Compaction project"))
        db.commit()
        repo = SessionRepository(db)
        session = repo.create(project_id="proj-1", title="Compaction test")
        admitted = repo.admit(
            session_id=str(session.id),
            resource_refs=(),
            content="Analyze revenue",
            idempotency_key="k1",
            llm_credential_id=None,
            api_base=None,
            model_name="gpt-4o",
            request_payload={},
        )
        summary = CompactionSummary(
            source="llm",
            compacted_through_turn_id="turn-1",
            compacted_turn_count=2,
            compacted_message_count=4,
            goal="Analyze revenue",
            verified_findings=["Revenue grew 12%"],
            artifact_index=[{"id": "artifact_1", "summary": "Revenue table"}],
        )
        RunRepository(db).save_session_compaction(
            session_id=str(session.id),
            compaction=summary.model_dump(mode="json"),
        )
        db.commit()

        snapshot = ContextAssembler(db).build(admitted.run_id)
        assert snapshot.compaction_summary is not None
        assert snapshot.compaction_summary.source == "cached"
        assert snapshot.compaction_summary.verified_findings == ["Revenue grew 12%"]

        bundle = PromptAssembler().assemble(
            definition=AgentDefinition(),
            context=snapshot,
        )
        # Compaction summary must live in user role with untrusted framing, never system role.
        system_msgs = [m for m in bundle.messages if m.get("role") == "system"]
        user_msgs = [m for m in bundle.messages if m.get("role") == "user"]
        assert all("compacted_context" not in str(m.get("content")) for m in system_msgs)
        assert any(
            '<dbfox_context source="compacted_context">' in str(m.get("content"))
            and "Revenue grew 12%" in str(m.get("content"))
            for m in user_msgs
        )
        assert bundle.budget["compaction_applied"] == 1
        assert bundle.budget["compacted_turn_count"] == 2
