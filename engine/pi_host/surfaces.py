"""Pi admission for the existing Visualization DLC and transient answer format."""
from __future__ import annotations

import re
from typing import get_args

from pydantic import BaseModel, TypeAdapter
from sqlalchemy import select
from sqlalchemy.orm import Session

from engine.agent.answer_submission import AnswerSubmission
from engine.agent.artifact import Artifact, ArtifactRelationType, ArtifactVisibility
from engine.agent.artifact_embed import artifact_embed_ids
from engine.agent.repositories.artifact import ArtifactRepository
from engine.agent.resource_refs import RunResourceDiscovery
from engine.json_codec import load_array, load_object
from engine.models import AgentObservationRecord, AgentToolInvocation

SNAPSHOT_TYPE = "dbfox.data.snapshot"
SURFACE_TYPE = "dbfox.visualization.generated_surface"
_FENCE = re.compile(r"^\x60{3}dbfox-ui-v2\r?\n([\s\S]*?)\r?\n\x60{3}\r?$", re.MULTILINE)
_EMBED = re.compile(r"\{\{artifact:artifact_[A-Za-z0-9_-]+\}\}")
_INTERACTIVE = re.compile(r"^\x60{3}dbfox-(?:ui|app)\r?\n([^\r\n]+)\r?\n[\s\S]*?^\x60{3}[ \t]*\r?$", re.MULTILINE)


def interactive_sources(text: str) -> list[dict]:
    """Local controls need no data authority. Only inspect the binding header."""
    sources = []
    for match in _INTERACTIVE.finditer(text):
        try:
            header = load_object(match[1])
        except ValueError:
            continue  # Invalid local markup remains readable as source.
        if "source" in header:
            sources.append(header)
        named = header.get("sources")
        if isinstance(named, dict):
            sources.extend(entry for entry in named.values() if isinstance(entry, dict) and "source" in entry)
    return sources


def check_interactive_sources(answer: AnswerSubmission, headers: list[dict], snapshots: dict[str, Artifact]) -> None:
    citations = [citation for part in answer.parts for citation in part.citations]
    for header in headers:
        index, version, fields = (header.get(k) for k in ("source", "version", "fields"))
        if type(index) is not int or not 1 <= index <= len(citations) or type(version) is not int:
            raise ValueError("Expected a cited snapshot and exact version")
        snapshot = snapshots.get(citations[index - 1])
        if not snapshot or snapshot.version != version:
            raise ValueError("Interactive source is not an inspected snapshot")
        columns = snapshot.payload.get("columns")
        if (not isinstance(columns, list) or not isinstance(fields, list) or not 1 <= len(fields) <= 12
                or not all(isinstance(f, str) and f in columns for f in fields) or len(set(fields)) != len(fields)):
            raise ValueError("Invalid snapshot fields")


def scoped_products(
    db: Session, run_id: str, discover: RunResourceDiscovery,
) -> tuple[dict[str, Artifact], dict[str, Artifact], dict[str, Artifact]]:
    """Compute exact-scope products of this Run; never infer access from a model's ID."""
    observed, _ = ArtifactRepository(db, resource_discovery=discover).observed_public_sources(run_id)
    products = [a for a in observed if a.run_id == run_id and len(a.resource_refs) == 1
                and a.visibility == ArtifactVisibility.PRIMARY]
    results = {a.id: a for a in products if a.type == "dbfox.data.result_view"
               and a.payload.get("evidenceKind") == "query_result"}
    snapshots = {
        a.id: a for a in products
        if a.type == SNAPSHOT_TYPE and a.schema_version == 2
        and a.payload.get("backend") == "duckdb_dataset" and a.payload.get("evidenceKind") == "query_snapshot"
        and not a.payload.get("truncated") and not a.payload.get("redacted")
        and isinstance(source := a.payload.get("sourceResultArtifactId"), str) and source in results
        and results[source].resource_refs == a.resource_refs
        and any(r.relation == ArtifactRelationType.DERIVED_FROM and r.artifact_id == source for r in a.relations)
    }
    surfaces = {
        a.id: a for a in products
        if a.type == SURFACE_TYPE and isinstance(source := a.payload.get("source"), str) and source in snapshots
        and snapshots[source].resource_refs == a.resource_refs
        and a.payload.get("version") == snapshots[source].version
        and any(r.relation == ArtifactRelationType.DERIVED_FROM and r.artifact_id == source for r in a.relations)
    }
    return results, snapshots, surfaces


def inspected_snapshot_ids(db: Session, run_id: str, result_inspect: str) -> set[str]:
    rows = db.scalars(select(AgentObservationRecord.artifact_ids_json).join(
        AgentToolInvocation, AgentToolInvocation.id == AgentObservationRecord.tool_invocation_id,
    ).where(
        AgentObservationRecord.run_id == run_id, AgentToolInvocation.run_id == run_id,
        AgentObservationRecord.status == "succeeded", AgentToolInvocation.status == "succeeded",
        AgentToolInvocation.tool_name == result_inspect,
    ))
    return {value for row in rows for value in load_array(str(row)) if isinstance(value, str)}


def answer_layouts(
    answer: AnswerSubmission, *, snapshots: dict[str, Artifact], surfaces: dict[str, Artifact],
    validator: type[BaseModel],
) -> None:
    """Keep accepted layouts scoped to an inspected snapshot and its cited version."""
    text = answer.text
    for aid in artifact_embed_ids(text):
        source = surfaces[aid].payload["source"] if aid in surfaces else None
        if not isinstance(source, str) or source not in snapshots or source not in answer.cited_artifact_ids:
            raise ValueError("Only a same-Run generated surface with cited provenance may be embedded")
    marker = chr(96) * 3 + "dbfox-ui-v2"
    if marker not in text:
        return
    block = _FENCE.search(text)
    if text.count(marker) != 1 or block is None:
        raise ValueError("Expected one standalone generated UI fence")
    if len(block[1].encode("utf-16-le")) // 2 > 8191:
        raise ValueError("Generated UI fence exceeds its size budget")
    lines = block[1].splitlines()
    if not 2 <= len(lines) <= 31:
        raise ValueError("Expected a header and bounded generated UI frames")
    header = load_object(lines[0])
    if set(header) != {"surface", "title", "source", "version", "columns"}:
        raise ValueError("Invalid generated UI header")
    slot = header["source"]
    citations = [citation for part in answer.parts for citation in part.citations]
    if not isinstance(slot, int) or isinstance(slot, bool) or not 1 <= slot <= len(citations):
        raise ValueError("Generated UI source must be a bound Evidence index")
    source = citations[slot - 1]
    if source not in snapshots or header["version"] != snapshots[source].version:
        raise ValueError("Generated UI requires a current inspected snapshot and exact version")
    node_type, = get_args(validator.model_fields["nodes"].annotation)
    node_validator = TypeAdapter(node_type)
    nodes: dict[str, dict] = {}
    for line in lines[1:]:
        action = load_object(line)
        if set(action) == {"put"} and isinstance(node := action["put"], dict):
            node_id = node.get("id")
            if not isinstance(node_id, str):
                raise ValueError("Missing generated UI component identity")
            node_validator.validate_python(node)
            nodes[node_id] = node
        elif set(action) == {"remove"} and isinstance(node_id := action["remove"], str) and node_id in nodes:
            del nodes[node_id]
        else:
            raise ValueError("Invalid generated UI action")
        if len(nodes) > 12:
            raise ValueError("Generated UI component budget exceeded")
    spec = validator.model_validate({**header, "source": source, "nodes": list(nodes.values())})
    columns = snapshots[source].payload.get("columns")
    bound_fields = getattr(spec, "bound_fields", None)
    if not isinstance(bound_fields, set) or not isinstance(columns, list) or not bound_fields.issubset(set(columns)):
        raise ValueError("Generated UI fields must exist in the bound snapshot")


def without_layouts(text: str) -> str:
    """Conversation replay should never reintroduce stale generated references."""
    return _EMBED.sub("", _FENCE.sub("", text))
