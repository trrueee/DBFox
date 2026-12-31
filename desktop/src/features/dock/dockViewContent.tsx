import { lazy, useEffect, useMemo, useRef, useState } from "react";
import {
  AtIcon,
  ArrowLeftIcon,
  CheckIcon,
} from "@/components/icons";
import { Button, EmptyState, LoadingState, Tooltip, TooltipTrigger, TooltipContent } from "../../components/ui";
import { openArtifactDock, persistDockMutation } from "../../stores/artifactDockStore";
import { useConversationStore } from "../../stores/conversationStore";
import { selectActiveWorkbenchReferences, useWorkspaceStore } from "../../stores/workspaceStore";
import { useConversationViewModel } from "../conversation/workspace/useConversationViewModel";
import { isPrimaryConversationArtifact } from "../conversation/workspace/conversationArtifactSelectors";
import { ArtifactViewHost } from "../workspace/artifacts/ArtifactViewHost";
import { WorkspaceShell } from "../workspace/WorkspaceShell";
import type { WorkspaceDockTab } from "../../types/workspace";
import type { DockShowToast } from "./types";
import { toArtifactEnvelope } from "../workspace/artifacts/artifactEnvelope";
import { getRuntimeSession } from "../../lib/api/client";

const ArtifactDock = lazy(() =>
  import("../conversation/workspace/ArtifactDock").then((module) => ({ default: module.ArtifactDock })),
);

export type { DockShowToast };

export function ArtifactsDockContent({ conversationId }: { conversationId: string }) {
  const viewModel = useConversationViewModel(conversationId);
  const {
    detail,
    items,
    artifacts,
    openConversation,
    selectArtifact,
    loadRunArtifacts,
  } = viewModel;
  const pendingRevealArtifactIdRef = useRef<string | null>(null);

  useEffect(() => {
    if (!detail && conversationId) void openConversation(conversationId);
  }, [conversationId, detail, openConversation]);

  const artifactRefsByRun = useMemo(() => {
    const refsByRun = new Map<string, Set<string>>();
    for (const item of items) {
      if (
        item.type !== "function_call_output"
        && !(item.type === "message" && item.payload.role === "assistant")
      ) continue;
      if (item.payload.artifact_refs.length === 0) continue;
      const artifactIds = refsByRun.get(item.run_id) ?? new Set<string>();
      for (const artifactRef of item.payload.artifact_refs) artifactIds.add(artifactRef.artifact_id);
      refsByRun.set(item.run_id, artifactIds);
    }
    return new Map([...refsByRun].map(([runId, artifactIds]) => [runId, [...artifactIds]]));
  }, [items]);
  const runIdByArtifactId = useMemo(() => {
    const runIds = new Map<string, string>();
    for (const [runId, artifactIds] of artifactRefsByRun) {
      for (const artifactId of artifactIds) runIds.set(artifactId, runId);
    }
    return runIds;
  }, [artifactRefsByRun]);

  useEffect(() => {
    for (const [runId, artifactIds] of artifactRefsByRun) {
      void loadRunArtifacts(conversationId, runId, artifactIds).catch(() => undefined);
    }
  }, [artifactRefsByRun, conversationId, loadRunArtifacts]);

  const primaryArtifacts = artifacts.filter(isPrimaryConversationArtifact);
  useEffect(() => {
    const artifactId = pendingRevealArtifactIdRef.current;
    if (!artifactId || !primaryArtifacts.some((artifact) => artifact.id === artifactId)) return;
    pendingRevealArtifactIdRef.current = null;
  }, [primaryArtifacts]);

  const handleSelectArtifact = (artifactId: string) => {
    if (!primaryArtifacts.some((artifact) => artifact.id === artifactId)) {
      const runId = runIdByArtifactId.get(artifactId);
      if (runId) {
        pendingRevealArtifactIdRef.current = artifactId;
        void loadRunArtifacts(conversationId, runId, [artifactId]).catch(() => {
          if (pendingRevealArtifactIdRef.current === artifactId) pendingRevealArtifactIdRef.current = null;
        });
      }
    }
    void selectArtifact(conversationId, artifactId);
  };

  if (!conversationId || artifacts.filter(isPrimaryConversationArtifact).length === 0) {
    return (
      <EmptyState
        title="暂无工件"
        description="分析完成后生成的结果、图表和笔记会显示在这里。"
      />
    );
  }

  return (
    <ArtifactDock
      artifacts={artifacts}
      selectedArtifactId={detail?.selected_artifact_id}
      onSelectArtifact={handleSelectArtifact}
      onOpenArtifact={(artifact) => openArtifactDock(artifact)}
    />
  );
}

function EvidencePosition({ value }: { value: unknown }) {
  const cell = value && typeof value === "object" && "result_cell" in value ? value.result_cell : null;
  if (cell && typeof cell === "object"
    && "row" in cell && typeof cell.row === "number" && Number.isSafeInteger(cell.row) && cell.row > 0
    && "column" in cell && typeof cell.column === "string" && "value" in cell && typeof cell.value === "string") {
    return <small>回答时核对了样本第 {cell.row} 行，列「{cell.column}」的值为 {cell.value}。重新查询时数据或顺序可能变化。</small>;
  }
  return <small>此引用关联完整结果，未记录更细的位置。</small>;
}

export function ArtifactDockContent({
  tab,
  showToast,
  onAsk,
}: {
  tab: WorkspaceDockTab;
  showToast: DockShowToast;
  onAsk: (reference: import("../../../../sdk/frontend/index").WorkbenchReference, message?: string) => void;
}) {
  const artifactId = tab.target?.type === "artifact" ? tab.target.id : "";
  const referenced = useWorkspaceStore(state => selectActiveWorkbenchReferences(state).some(reference => reference.artifactId === artifactId));
  const artifact = useConversationStore((s) => s.artifactsById[artifactId]);
  const evidenceId = tab.target?.type === "artifact" ? tab.target.evidenceId : undefined;
  const evidence = useConversationStore(state => {
    if (!evidenceId) return undefined;
    const detail = state.detailById[tab.sessionId ?? artifact?.session_id ?? ""];
    for (const item of detail?.items ?? []) {
      if (item.type !== "message") continue;
      const match = item.payload.evidence.find(candidate => candidate.id === evidenceId && candidate.artifact_id === artifactId);
      if (match) return match;
    }
    return undefined;
  });
  const loadArtifact = useConversationStore((s) => s.loadArtifact);
  const updateDockTab = useWorkspaceStore((s) => s.updateDockTab);
  const activeProjectId = useWorkspaceStore((s) => s.activeProjectId);
  const projectId = tab.projectId ?? activeProjectId;
  const [loadFailed, setLoadFailed] = useState(false);
  const [readAttempt, setReadAttempt] = useState(0);

  useEffect(() => {
    if (artifact || !artifactId || !projectId) return;
    const controller = new AbortController();
    const generation = getRuntimeSession().generation;
    void loadArtifact(projectId, artifactId, {
      signal: controller.signal,
      beforeCommit: () => {
        controller.signal.throwIfAborted();
        if (generation !== getRuntimeSession().generation
          || useWorkspaceStore.getState().activeProjectId !== projectId) {
          throw new Error("Artifact read is no longer active in this project.");
        }
      },
    }).catch(() => {
      if (!controller.signal.aborted) setLoadFailed(true);
    });
    return () => controller.abort();
  }, [artifact, artifactId, projectId, loadArtifact, readAttempt]);

  if (!artifact) {
    return (
      <WorkspaceShell
        title={tab.title}
        description="此标签引用工件，内容由已注册的视图负责读取。"
        showHeader={false}
        aria-label={tab.title}
        bodyClassName="workspace-shell__body--artifact"
      >
        {loadFailed || !artifactId || !projectId ? (
          <div>
            <EmptyState
              title="无法载入成果"
              description="请确认成果仍属于当前项目，或重试读取。"
            />
            <Button variant="outline" size="sm" onClick={() => {
              setLoadFailed(false);
              setReadAttempt((attempt) => attempt + 1);
            }}>
              重试
            </Button>
          </div>
        ) : <LoadingState label="正在读取成果" />}
      </WorkspaceShell>
    );
  }

  const envelope = toArtifactEnvelope(artifact);

  return (
    <WorkspaceShell
      title={artifact.title}
      description="同一工件在工作区中的交互视图。"
      showHeader={false}
      aria-label={artifact.title}
      bodyClassName="workspace-shell__body--artifact"
    >
      <div className="workspace-artifact-context-action">
        <Tooltip><TooltipTrigger asChild>
        <Button
          type="button"
          variant="ghost"
          size="icon-sm"
          aria-label={referenced ? "已引用到输入框" : "引用到输入框"}
          disabled={referenced}
          onClick={() => {
            onAsk({
              label: artifact.title,
              artifactId: artifact.id,
            });
          }}
        >
          {referenced ? <CheckIcon size={20} aria-hidden="true" /> : <AtIcon size={20} aria-hidden="true" />}
        </Button>
        </TooltipTrigger><TooltipContent>{referenced ? "已引用到输入框" : "引用到输入框"}</TooltipContent></Tooltip>
      </div>
      {evidenceId ? <aside className="workspace-evidence-context" aria-label="引用依据" key={evidenceId}>
        <div className="workspace-evidence-context__header">
          <span className="workspace-evidence-context__eyebrow">回答中的依据</span>
          <Button type="button" variant="ghost" size="sm" onClick={() => {
            const findSource = () => Array.from(document.querySelectorAll<HTMLAnchorElement>("[data-evidence-id]"))
              .find(element => element.dataset.evidenceId === evidenceId);
            if (!findSource()) { showToast("请回到原对话查看这处引用。", "info"); return; }
            useWorkspaceStore.getState().setDockOpen(false);
            requestAnimationFrame(() => findSource()?.focus());
          }}><ArrowLeftIcon size={14} aria-hidden="true" />返回原文</Button>
        </div>
        {evidence ? <>
          <p>{evidence.label}</p>
          {evidence.locator.kind === "artifact" ? <EvidencePosition value={evidence.locator.value} /> : null}
        </> : <p role="status">此引用的上下文暂不可用，以下展示来源结果。</p>}
      </aside> : null}
      <ArtifactViewHost
        artifact={envelope}
        surface="workspace"
        onAsk={message => onAsk({ label: artifact.title, artifactId: artifact.id }, message)}
        onToast={showToast}
        selectedViewId={tab.selectedViewId}
        onSelectedViewChange={(selectedViewId) => {
          updateDockTab(tab.viewKey, { selectedViewId });
          persistDockMutation(tab.sessionId ?? artifact.session_id, {
            action: "update_state",
            surface_key: tab.viewKey,
            state: { selectedViewId },
          });
        }}
        resolveArtifact={(relatedId) => {
            const related = useConversationStore.getState().artifactsById[relatedId];
            return related ? toArtifactEnvelope(related) : null;
        }}
        openArtifact={(value) => {
            const canonical = useConversationStore.getState().artifactsById[value.id];
            openArtifactDock(canonical ?? value, { projectId, sessionId: artifact.session_id });
        }}
      />
    </WorkspaceShell>
  );
}

