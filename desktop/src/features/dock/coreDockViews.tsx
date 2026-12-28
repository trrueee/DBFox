import { lazy, Suspense } from "react";
import {
  GitBranchIcon,
  SparkleIcon,
  TerminalWindowIcon,
  MonitorIcon,
  GlobeSimpleIcon,
} from "@/components/icons";
import { LoadingState } from "../../components/ui";
import { useConversationStore } from "../../stores/conversationStore";
import type { DockViewContribution } from "./types";
import { CORE_DOCK_VIEW_TYPES } from "../dlc/coreContributionIds";
import { useDlcStore } from "../dlc/extensionStore";
import { ProjectWorkbench } from "../resources/ProjectWorkbench";
import { artifactKind, ResourceIcon } from "../../components/resources/resourcePresentation";
import type { WorkspaceDockTab } from "../../types/workspace";

const iconProps = { size: 16, "aria-hidden": true as const };
const ArtifactDockContent = lazy(() =>
  import("./dockViewContent").then((module) => ({ default: module.ArtifactDockContent })),
);
const ArtifactsDockContent = lazy(() =>
  import("./dockViewContent").then((module) => ({ default: module.ArtifactsDockContent })),
);
const ExecutionJobsDock = lazy(() =>
  import("./ExecutionJobsDock").then((module) => ({ default: module.ExecutionJobsDock })),
);
const EngineeringDock = lazy(() => import("../engineering/EngineeringDock"));
const ComputerDock = lazy(() => import("../computer/ComputerDock").then(module => ({ default: module.ComputerDock })));
const BrowserDock = lazy(() => import("../browser/BrowserDock").then(module => ({ default: module.BrowserDock })));
const InteractiveDock = lazy(() => import("../generatedUi/InteractiveDocument").then(m => ({ default: m.InteractiveDock })));

function ArtifactTabIcon({ view }: { view: WorkspaceDockTab }) {
  const artifactId = view.target?.type === "artifact" ? view.target.id : undefined;
  const artifact = useConversationStore(state => artifactId ? state.artifactsById[artifactId] : undefined);
  return <ResourceIcon size={16} name={artifact?.title ?? view.title}
    kind={artifact ? artifactKind(artifact.type, artifact.title) : undefined} />;
}

export const coreDockViews: readonly DockViewContribution[] = [
  {
    viewType: CORE_DOCK_VIEW_TYPES.engineering,
    preferredWidth: 820,
    icon: () => <GitBranchIcon {...iconProps} />,
    resolveTitle: () => "数据准备",
    isVisible: (view, context) => !!view.projectId && view.projectId === context.activeProjectId,
    render: (view, context) => view.projectId && view.projectId === context.activeProjectId
      ? <Suspense fallback={<LoadingState label="正在打开数据准备" />}>
          <EngineeringDock key={view.viewKey} projectId={view.projectId} />
        </Suspense> : null,
  },
  {
    viewType: CORE_DOCK_VIEW_TYPES.projectWorkbench,
    icon: view => useDlcStore.getState().contributions.connectors.find(item => item.id === view.stateKey)?.icon,
    resolveTitle: view => view.title,
    isVisible: (view, context) => Boolean(view.projectId && view.stateKey) && view.projectId === context.activeProjectId,
    render: (view, context) => view.stateKey && view.projectId === context.activeProjectId
      ? <ProjectWorkbench connectorId={view.stateKey} projectId={view.projectId} /> : null,
  },
  {
    viewType: CORE_DOCK_VIEW_TYPES.interactive,
    preferredWidth: 680,
    icon: () => <SparkleIcon {...iconProps} />,
    resolveTitle: view => view.title,
    isVisible: (view, context) => !!view.sessionId && view.sessionId === context.activeConversationId,
    render: view => <Suspense fallback={<LoadingState label="正在打开界面" />}>
      <InteractiveDock key={view.viewKey} tab={view} />
    </Suspense>,
  },
  {
    viewType: CORE_DOCK_VIEW_TYPES.browser,
    preferredWidth: 680,
    icon: () => <GlobeSimpleIcon {...iconProps} />,
    resolveTitle: view => view.title,
    isVisible: (view, context) => view.projectId === context.activeProjectId,
    render: view => <Suspense fallback={<LoadingState label="正在打开浏览器" />}><BrowserDock tab={view} /></Suspense>,
  },
  {
    viewType: CORE_DOCK_VIEW_TYPES.computer,
    preferredWidth: 500,
    icon: () => <MonitorIcon {...iconProps} />,
    resolveTitle: () => "电脑",
    isVisible: (view, context) => Boolean(view.sessionId) && (view.sessionId === context.activeConversationId || view.stateKey === context.workbenchScopeId),
    render: view => <Suspense fallback={<LoadingState label="正在载入电脑工作台" />}><ComputerDock key={view.sessionId} conversationId={view.sessionId ?? ""} /></Suspense>,
  },
  {
    viewType: CORE_DOCK_VIEW_TYPES.execution,
    preferredWidth: 430,
    icon: () => <TerminalWindowIcon {...iconProps} />,
    resolveTitle: (view) => view.title,
    isVisible: (view, context) => view.target?.type === "conversation" && view.target.id === context.activeConversationId,
    render: (view) => (
      <Suspense fallback={<LoadingState label="正在载入运行输出" />}>
        <ExecutionJobsDock key={view.viewKey} conversationId={view.sessionId ?? ""} jobId={view.stateKey} />
      </Suspense>
    ),
  },
  {
    viewType: CORE_DOCK_VIEW_TYPES.artifacts,
    preferredWidth: 560,
    icon: () => <SparkleIcon {...iconProps} />,
    resolveTitle: () => "成果",
    isVisible: (view, context) =>
      Boolean(context.activeConversationId)
      && view.target?.type === "conversation"
      && view.target.id === context.activeConversationId,
    render: (view) => (
      <Suspense fallback={<LoadingState label="正在载入工作台" />}>
        <ArtifactsDockContent
          conversationId={view.target?.type === "conversation" ? view.target.id : ""}
        />
      </Suspense>
    ),
  },
  {
    viewType: CORE_DOCK_VIEW_TYPES.artifact,
    preferredWidth: 600,
    icon: (view) => <ArtifactTabIcon view={view} />,
    resolveTitle: (view) => view.title,
    isVisible: (view, context) => {
      if (view.target?.type !== "artifact") return false;
      // Explicit Host navigation verifies the artifact's Project before adding
      // this existing tab metadata. Action Runs need not be the active chat.
      if (view.projectId) return view.projectId === context.activeProjectId;
      const artifactId = view.target?.type === "artifact" ? view.target.id : "";
      const convId = useConversationStore.getState().artifactsById[artifactId]?.session_id;
      return (
        Boolean(context.activeConversationId)
        && (!convId || convId === context.activeConversationId)
      );
    },
    render: (view, context) => (
      <Suspense fallback={<LoadingState label="正在载入工作台" />}>
        <ArtifactDockContent
          key={`${view.viewKey}:${context.activeProjectId ?? ""}`}
          tab={view}
          showToast={context.showToast}
          onAsk={context.onAsk}
        />
      </Suspense>
    ),
  },
];
