import type { ConversationArtifact } from "../types/conversation";
import type { DockMutationRequest } from "../lib/api/generated/types.gen";
import { mutateConversationDockApiV1ConversationsConversationIdDockPatch } from "../lib/api/generated/sdk.gen";
import { getRuntimeSession } from "../lib/api/client";
import type { WorkspaceDockTab } from "../types/workspace";
import { selectActiveConversationId, useWorkspaceStore } from "./workspaceStore";

const pendingDockMutations = new Map<string, Promise<void>>();

export function mutateSessionDock(conversationId: string, body: DockMutationRequest, projectId?: string): Promise<void> {
  const generation = getRuntimeSession().generation;
  const assertCurrent = () => {
    if (generation !== getRuntimeSession().generation) throw new Error("工作区连接已更新，请重试。");
  };
  const request = (pendingDockMutations.get(conversationId) ?? Promise.resolve()).catch(() => undefined).then(async () => {
    assertCurrent();
    const { data } = await mutateConversationDockApiV1ConversationsConversationIdDockPatch({
      path: { conversation_id: conversationId }, body, throwOnError: true,
    });
    assertCurrent();
    if (projectId) useWorkspaceStore.getState().syncSessionDock(conversationId, data, projectId);
  });
  pendingDockMutations.set(conversationId, request);
  const clear = () => {
    if (pendingDockMutations.get(conversationId) === request) pendingDockMutations.delete(conversationId);
  };
  void request.then(clear, clear);
  return request;
}

export function persistDockMutation(
  conversationId: string | null | undefined,
  body: DockMutationRequest,
): void {
  if (!conversationId) return;
  void mutateSessionDock(conversationId, body).catch(() => undefined);
}

/** Open a product Dock tab. Project files use the same command from the tree and from references. */
export function openWorkbenchDockTab(tab: WorkspaceDockTab, activate = true): void | Promise<void> {
  const state = useWorkspaceStore.getState();
  const conversationId = selectActiveConversationId(state);
  const target = tab.target;
  if (!conversationId || tab.viewType !== "dbfox.workspace.file" || target?.type !== "object") {
    state.openDockTab(tab, activate);
    return;
  }
  if (!state.activeProjectId || (tab.projectId && tab.projectId !== state.activeProjectId)
    || (tab.sessionId && tab.sessionId !== conversationId) || !target.authority) {
    throw new Error("项目文件不可在当前会话打开。");
  }
  const { object, authority, locator } = target;
  return mutateSessionDock(conversationId, {
    action: "present", kind: "resource", title: tab.title,
    resource_target: { object, authority, locator }, preview: tab.preview, focus: activate,
  }, state.activeProjectId);
}

/** Dock commands only. Artifact data remains authoritative in conversationStore. */
export function openArtifactsDock(conversationId: string, activate = true): void {
    const viewKey = `core.artifacts:${conversationId}`;
    useWorkspaceStore.getState().openDockTab(
      {
        viewKey,
        viewType: "core.artifacts",
        title: "成果",
        closeable: false,
        target: {
          type: "conversation",
          id: conversationId,
        },
      },
      activate,
    );
}

export function openArtifactDock(
  artifact: Pick<ConversationArtifact, "id" | "title">,
  options: { activate?: boolean; selectedViewId?: string; projectId?: string; sessionId?: string; evidenceId?: string; preview?: boolean } = {},
): void {
    const viewKey = `core.artifact:${artifact.id}`;
    useWorkspaceStore.getState().openDockTab(
      {
        viewKey,
        viewType: "core.artifact",
        title: artifact.title,
        closeable: true,
        preview: options.preview,
        sessionId: options.sessionId,
        ...(options.projectId ? { projectId: options.projectId } : {}),
        target: {
          type: "artifact",
          id: artifact.id,
          evidenceId: options.evidenceId,
        },
        selectedViewId: options.selectedViewId,
      },
      options.activate ?? true,
    );
}
