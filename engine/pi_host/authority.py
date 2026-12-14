"""Project a bounded, still-authorized conversation. No raw provider transcripts."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from engine.agent.repositories.artifact import ArtifactRepository
from engine.agent.repositories.run import RunRepository
from engine.agent.resource_refs import (
    ProjectResourceDescriptor, RunResourceDiscovery, resource_refs_for_run,
)
from engine.agent.run import RunStatus
from engine.json_codec import load_object
from engine.models import AgentRun, AgentSession, AgentSessionInput
from engine.pi_host.admission import DATABASE, ENGINE_ID
from engine.pi_host.surfaces import scoped_products, without_layouts
from engine.resource import ResourceScopeRef


def narrow(discover: RunResourceDiscovery) -> RunResourceDiscovery:
    def scoped(db: Session, run_id: str) -> tuple[ProjectResourceDescriptor, ...]:
        run = db.get(AgentRun, run_id)
        if run is None:
            return ()
        request = load_object(str(run.request_json))
        aggregate = db.get(AgentSession, str(run.session_id))
        admitted = db.get(AgentSessionInput, str(run.input_id))
        if (
            request.get("execution_engine") != ENGINE_ID or aggregate is None or aggregate.deleted_at
            or not aggregate.project_id or request.get("execution_project") != aggregate.project_id
            or admitted is None or admitted.run_id != run.id or admitted.session_id != aggregate.id
        ):
            return ()
        frozen = resource_refs_for_run(db, run)
        if len(frozen) != 1 or frozen[0].kind != DATABASE:
            return ()
        return tuple(d for d in discover(db, run_id) if d.to_scope_ref() == frozen[0])
    return scoped


def current_results(db: Session, run_id: str, discover: RunResourceDiscovery) -> set[str]:
    sources, _ = ArtifactRepository(db, resource_discovery=discover).observed_public_sources(run_id)
    return {item.id for item in sources if item.run_id == run_id
            and item.type == "dbfox.data.result_view" and item.payload.get("evidenceKind") == "query_result"}


def history_for(
    db: Session, run: AgentRun, scope: ResourceScopeRef, discover: RunResourceDiscovery,
    *, context_length: int | None = None,
) -> list[dict[str, str]]:
    scan_limit, pair_limit = (4, 4) if context_length is None else (32, 16)
    prior = select(AgentRun).where(
        AgentRun.session_id == run.session_id, AgentRun.session_sequence < run.session_sequence,
        AgentRun.status == RunStatus.COMPLETED.value, AgentRun.model_name == run.model_name,
    ).order_by(AgentRun.session_sequence.desc()).limit(scan_limit)
    result: list[dict[str, str]] = []
    # Treat bytes as an upper-bound proxy, not a tokenizer. Reserve most of the
    # advertised model window for the live Run and its observed results.
    remaining = 4096 if context_length is None else min(32768, max(1024, context_length // 2))
    payload = load_object(str(run.request_json))
    for previous in db.scalars(prior):
        if len(result) >= pair_limit:
            break
        old_id = str(previous.id)
        old = load_object(str(previous.request_json))
        if (old.get("model_digest") != payload["model_digest"]
                or old.get("execution_catalog", False) != payload.get("execution_catalog", False)
                or old.get("execution_workspace", False) != payload.get("execution_workspace", False)
                or resource_refs_for_run(db, previous) != (scope,) or not discover(db, old_id)):
            continue
        submitted = RunRepository(db).latest_completed_answer(old_id).submitted_answer
        if not submitted or not submitted.cited_artifact_ids:
            continue
        if old.get("execution_workspace") is True:
            results, snapshots, _ = scoped_products(db, old_id, scope, discover)
            authorized = results.keys() | snapshots.keys()
        else:
            authorized = current_results(db, old_id, discover)
        if not submitted.cited_artifact_ids <= authorized:
            continue
        # Do not seed stale citation IDs, tool responses or partial/compressed turns.
        question = str(previous.question)
        answer = without_layouts("".join(part.text for part in submitted.parts))
        remaining -= len((question + answer).encode("utf-8"))
        if remaining < 0:
            break
        result.append({"question": question, "answer": answer})
    return list(reversed(result))
