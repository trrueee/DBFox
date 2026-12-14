import React from "react";
import { createComparisonReportView } from "./historicalSalesTargetView.js";
import "./historicalSalesTargetView.css";
import { ResourceIcon } from "../../../components/resources/resourcePresentation";
import { DATAFRAME_REPRESENTATION_TYPE } from "../../../lib/api/representation";
import { GeneratedSurface } from "../../generatedUi/GeneratedSurface";
import { parseSavedSurface } from "../../generatedUi/protocol";
import { bindArtifactSnapshot } from "../../conversation/workspace/inlineSnapshot";
import { TableArtifactView } from "./TableArtifactView";
import type { ArtifactViewContribution } from "./types";
import { asRecord } from "./types";
import { CORE_ARTIFACT_VIEW_IDS } from "../../dlc/coreContributionIds";
import { EXECUTION_LOG_REPRESENTATION, ExecutionArtifactView } from "./ExecutionArtifactView";
import { ComputerArtifactView } from "../../computer/ComputerArtifactView";
import { COMPUTER_REPRESENTATION } from "../../../lib/api/computer";

/**
 * Host-owned projections of stored Artifacts and public Representations.
 * The retired sales target report is rendered from its stored versioned payload.
 */
export const hostArtifactViews: ReadonlyArray<ArtifactViewContribution<unknown>> = [
  {
    id: "core.generated-analysis",
    title: "交互分析",
    priority: 90,
    surfaces: ["inline", "workspace"],
    artifactTypes: [{ type: "dbfox.visualization.generated_surface", schemaVersions: [1] }],
    parsePayload: asRecord,
    render: (artifact, payload, context) => {
      const surface = parseSavedSurface(payload);
      if (!surface || typeof surface.source !== "string" || !artifact.session_id
        || artifact.status !== "completed" || artifact.visibility !== "primary"
        || !artifact.relations?.some(link => link.relation === "derived_from" && link.artifact_id === surface.source)) {
        return <p role="status">交互界面未绑定到可用的数据源。</p>;
      }
      const source = context.resolveArtifact?.(surface.source);
      if (!source || source.id !== surface.source || source.session_id !== artifact.session_id) {
        return <p role="status">交互界面的源快照不在当前会话。</p>;
      }
      const binding = bindArtifactSnapshot(source, surface.version);
      return binding ? <GeneratedSurface surface={surface} binding={binding}
        onAsk={context.onAsk} onOpenSource={context.openArtifact ? () => context.openArtifact?.(source) : undefined} />
        : <p role="status">快照版本或权限已变化，未读取数据。</p>;
    },
  },
  {
    ...createComparisonReportView(React, ResourceIcon),
    id: CORE_ARTIFACT_VIEW_IDS.historicalSalesTarget,
    title: "历史目标对比",
    priority: 20,
  },
  {
    id: CORE_ARTIFACT_VIEW_IDS.computerCapture, title: "电脑证据", priority: 90, surfaces: ["workspace"],
    representationTypes: [COMPUTER_REPRESENTATION], parsePayload: asRecord,
    render: (artifact, _payload, context) => <ComputerArtifactView key={artifact.id} artifact={artifact} context={context} />,
  },
  {
    id: CORE_ARTIFACT_VIEW_IDS.executionLog,
    title: "运行输出",
    priority: 90,
    surfaces: ["workspace"],
    representationTypes: [EXECUTION_LOG_REPRESENTATION],
    parsePayload: asRecord,
    render: (artifact, _payload, context) => <ExecutionArtifactView artifact={artifact} context={context} />,
  },
  {
    id: CORE_ARTIFACT_VIEW_IDS.dataframeTable,
    title: "表格",
    priority: 90,
    surfaces: ["inline", "workspace"],
    representationTypes: [DATAFRAME_REPRESENTATION_TYPE],
    parsePayload: asRecord,
    render: (artifact, _payload, context) => (
      <TableArtifactView
        artifact={artifact}
        onToast={context.onToast}
        onOpenArtifact={context.openArtifact}
        mode={context.surface}
        canExportParquet={context.representations.available.some((representation) => (
          representation.representation_type === DATAFRAME_REPRESENTATION_TYPE
          && representation.operations.some((operation) => operation.name === "export.parquet" && operation.result_kind === "stream")
        ))}
      />
    ),
  },
];
