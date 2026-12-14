"""Visualization DLC contribution registration."""

from dbfox_dlc_api import (
    BackendExtensionHost,
    CapabilityGuidanceSpec,
    DATAFRAME_REPRESENTATION_TYPE,
    ToolKey,
)

from .authored_dataset import AuthoredDatasetDataFrameProvider
from .contracts import (
    AUTHORED_DATASET_ARTIFACT_TYPE,
    LEGACY_DATA_CHART_ARTIFACT_TYPE,
    VISUALIZATION_ARTIFACT_TYPE,
    AuthoredDatasetArtifactPayload,
    LegacyDataChartArtifactPayload,
    VisualizationArtifactPayload,
    VisualizationArtifactPayloadV2,
)
from .tool import VisualizationCreateTool
from .reports import register_reports
from .generated_surface import GENERATED_SURFACE_TYPE, GeneratedSurface, GeneratedSurfaceTool


def register(host: BackendExtensionHost) -> None:
    register_reports(host)
    host.tools.register(VisualizationCreateTool())
    host.tools.register(GeneratedSurfaceTool())
    host.artifacts.register(GENERATED_SURFACE_TYPE, 1, GeneratedSurface)
    host.agent_guidance.register(CapabilityGuidanceSpec(
        id="generated_analysis_surfaces", version="1",
        instructions=(
            "Use generated_surface_create when a linked filter, counts and detail over an existing "
            "query snapshot would help the user explore. Choose the components and fields for the "
            "question; do not substitute bounded page counts for whole-dataset results. After the "
            "tool confirms the Artifact, embed it using the ordinary Artifact reference. "
            "For a transient layout without a saved Artifact, a standalone dbfox-ui-v2 fence is "
            "available only in the accepted final answer with an Evidence citation to a current-run "
            "query snapshot observed through result_inspect. Its first JSON line is {surface,title,source,version,columns}, where "
            "source is the one-based Evidence citation; subsequent lines are {put:node} or {remove:id}. "
            "Use the generated surface tool's node schema; do not include data values or actions."
        ),
        applies_to_artifact_types=(GENERATED_SURFACE_TYPE,),
        tool_refs=(ToolKey(owner_id="dbfox.visualization", local_name="generated_surface_create"),),
    ))
    host.artifacts.register(
        VISUALIZATION_ARTIFACT_TYPE,
        1,
        VisualizationArtifactPayload,
    )
    host.artifacts.register(
        VISUALIZATION_ARTIFACT_TYPE,
        2,
        VisualizationArtifactPayloadV2,
    )
    host.artifacts.register(
        AUTHORED_DATASET_ARTIFACT_TYPE,
        1,
        AuthoredDatasetArtifactPayload,
    )
    host.artifacts.register_representation(
        AUTHORED_DATASET_ARTIFACT_TYPE,
        DATAFRAME_REPRESENTATION_TYPE,
        AuthoredDatasetDataFrameProvider(),
    )
    host.artifacts.register(
        LEGACY_DATA_CHART_ARTIFACT_TYPE,
        1,
        LegacyDataChartArtifactPayload,
    )
    host.agent_guidance.register(
        CapabilityGuidanceSpec(
            id="visual_explanation",
            version="1",
            instructions=(
                "Use visualization_create only when a visual structure materially improves "
                "the answer: trends, comparisons, distributions, composition, relationships, "
                "a KPI summary, or a small KPI-plus-chart explanation. Do not create a visual "
                "obvious value or merely because tabular data exists.\n"
                "Choose Vega-Lite by default. Use restricted Vega only for an interaction or "
                "layout that Vega-Lite cannot express. Never provide URLs, executable code, "
                "or embedded source rows in a spec; use the named dbfox_source dataset.\n"
                "When using an Artifact source, inspect its DataFrame fields and preserve its "
                "meaning. The source must have been produced in the current Run: reading a "
                "historical Artifact with result_inspect does not create a current-Run source. "
                "For a previous query result, validate its source SQL and execute it through "
                "the Data tools in this Run, then use the newly produced result as the source. "
                "Do not retry the historical source or copy observed rows into an inline dataset. "
                "When using small model-knowledge or user-provided data, label it "
                "truthfully. The Tool materializes those rows as a separate authored-dataset "
                "Artifact; never present that source as observed evidence.\n"
                "After creation, embed the Visualization Artifact near the explanation it "
                "supports when that improves the final answer; do not duplicate it mechanically."
            ),
            applies_to_artifact_types=(VISUALIZATION_ARTIFACT_TYPE,),
            tool_refs=(
                ToolKey(
                    owner_id="dbfox.visualization",
                    local_name="visualization_create",
                ),
            ),
        )
    )
