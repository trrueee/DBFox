"""Publish an authored generated surface through the ordinary Artifact pipeline."""

from __future__ import annotations

from typing import Annotated, Literal

from dbfox_dlc_api import (
    ArtifactDraft,
    ArtifactRelationDraft,
    ArtifactRelationType,
    ArtifactRepresentationError,
    ArtifactRepresentationRequest,
    ArtifactVisibility,
    BaseModel,
    BaseTool,
    ConfigDict,
    DATAFRAME_REPRESENTATION_TYPE,
    DataFramePage,
    ExtensionToolRunContext,
    Field,
    ToolExecutionSpec,
    ToolInputError,
    ToolObservationProjection,
    ToolOutcome,
    ToolOutputModel,
    ToolPolicy,
    ToolPresentation,
    ToolSemanticSpec,
)
from pydantic import model_validator

GENERATED_SURFACE_TYPE = "dbfox.visualization.generated_surface"
NodeId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")]
Title = Annotated[str, Field(min_length=1, max_length=96, pattern=r"\S")]
Source = Annotated[str, Field(max_length=128, pattern=r"^artifact_[A-Za-z0-9_-]+$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Note(Strict):
    id: NodeId
    type: Literal["text"]
    text: str = Field(min_length=1, max_length=300)


class Select(Strict):
    id: NodeId
    type: Literal["select"]
    title: Title
    field: str = Field(min_length=1, max_length=96)


class Count(Strict):
    id: NodeId
    type: Literal["count"]
    title: Title
    where: NodeId | None = None


class Table(Strict):
    id: NodeId
    type: Literal["table"]
    title: Title
    fields: list[Annotated[str, Field(min_length=1, max_length=96)]] = Field(min_length=1, max_length=8)
    where: NodeId | None = None


class Bars(Strict):
    id: NodeId
    type: Literal["bars"]
    title: Title
    field: str = Field(min_length=1, max_length=96)
    where: NodeId | None = None


Node = Annotated[Note | Select | Count | Table | Bars, Field(discriminator="type")]


class GeneratedSurface(Strict):
    surface: NodeId
    source: Source
    version: int = Field(ge=1, le=2**53 - 1)
    title: Title
    columns: Literal[1, 2]
    nodes: list[Node] = Field(min_length=1, max_length=12)

    @property
    def bound_fields(self) -> set[str]:
        return {field for n in self.nodes for field in (
            n.fields if isinstance(n, Table) else [n.field] if isinstance(n, (Select, Bars)) else []
        )}

    @model_validator(mode="after")
    def verify_graph(self) -> GeneratedSurface:
        selectors = {node.id for node in self.nodes if isinstance(node, Select)}
        if (len({node.id for node in self.nodes}) != len(self.nodes)
                or any(isinstance(node, Table) and len(set(node.fields)) != len(node.fields) for node in self.nodes)
                or any(n.where is not None and n.where not in selectors
                       for n in self.nodes if isinstance(n, (Count, Table, Bars)))
                or len(self.bound_fields) > 12
                or self.bound_fields.intersection({"__proto__", "constructor", "prototype"})
                or len(self.model_dump_json(exclude_none=True)) > 7700):
            raise ValueError("Invalid generated surface graph or exceeded size budget.")
        return self


class SurfaceOutput(ToolOutputModel):
    source_artifact_id: str
    block_count: int


class GeneratedSurfaceTool(BaseTool[GeneratedSurface, SurfaceOutput]):
    name = "generated_surface_create"
    version = "1"
    group = "visualization"
    description = (
        "Publish a durable interactive analytical surface over one authorized query snapshot in the same conversation. "
        "Compose typed text, select, count, table and category frequency bars; attach a component's "
        "where to the id of a select to link its local filter. The UI uses only an explicitly opened "
        "bounded snapshot page, not live SQL, model-supplied data, or a whole-dataset aggregate."
    )
    input_model = GeneratedSurface
    output_model = SurfaceOutput
    policy = ToolPolicy(risk_level="safe")
    execution = ToolExecutionSpec(recovery="retry_safe", concurrency="parallel_safe")
    semantics = ToolSemanticSpec(produces=(GENERATED_SURFACE_TYPE,), publishes_artifact_references=True)
    presentation = ToolPresentation(title="生成交互分析界面", category="visualize")

    def run(self, spec: GeneratedSurface, context: ExtensionToolRunContext) -> ToolOutcome[SurfaceOutput]:
        try:
            artifact = context.artifact(spec.source)
            manifest = artifact.payload
            if (artifact.version != spec.version or artifact.visibility != ArtifactVisibility.PRIMARY
                    or artifact.schema_version != 2 or not isinstance(manifest, dict)
                    or manifest.get("backend") != "duckdb_dataset"
                    or manifest.get("evidenceKind") != "query_snapshot"
                    or manifest.get("truncated") or manifest.get("redacted")):
                raise ValueError("invalid source")
            read = context.read_artifact_representation(spec.source, DATAFRAME_REPRESENTATION_TYPE,
                ArtifactRepresentationRequest(operation="page", parameters={"page": 1, "page_size": 1, "count_mode": "none"}))
            frame = DataFramePage.model_validate(read.payload)
            if (read.consistency != "durable_snapshot" or frame.source_truncated or read.warnings
                    or read.source_fingerprint != manifest.get("queryFingerprint")
                    or not spec.bound_fields.issubset({field.name for field in frame.fields})):
                raise ValueError("invalid representation")
        except (ArtifactRepresentationError, RuntimeError, ValueError, ToolInputError):
            raise ToolInputError("Generated surfaces require a readable versioned query snapshot with the specified fields.") from None
        return ToolOutcome(
            output=SurfaceOutput(source_artifact_id=spec.source, block_count=len(spec.nodes)),
            artifacts=(ArtifactDraft(
                key="generated_surface",
                type=GENERATED_SURFACE_TYPE, schema_version=1, title=spec.title,
                payload=spec.model_dump(mode="json", exclude_none=True), resource_refs=artifact.resource_refs,
                relations=(ArtifactRelationDraft(relation=ArtifactRelationType.DERIVED_FROM, artifact_id=artifact.id),),
                select_if_none=True,
            ),),
        )

    def project_observation(self, *, status, output, artifacts):
        target = next((a for a in artifacts if str(getattr(a, "type", "")) == GENERATED_SURFACE_TYPE), None)
        if status != "success" or target is None:
            return ToolObservationProjection(summary="交互界面创建失败。")
        return ToolObservationProjection(
            summary="已创建可重开的交互分析界面。",
            facts={"surface_artifact_id": target.id, "source_artifact_id": output.get("source_artifact_id")},
        )
