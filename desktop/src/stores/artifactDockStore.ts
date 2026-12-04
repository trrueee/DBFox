import type { ConversationArtifact } from "../types/conversation";
import type { DockMutationRequest } from "../lib/api/generated/types.gen";
import { mutateConversationDockApiV1ConversationsConversationIdDockPatch } from "../lib/api/generated/sdk.gen";
import { useWorkspaceStore } from "./workspaceStore";

export function persistDockMutation(
  conversationId: string | null | undefined,
  body: DockMutationRequest,
): void {
  if (!conversationId) return;
  void mutateConversationDockApiV1ConversationsConversationIdDockPatch({
    path: { conversation_id: conversationId },
    body,
  }).catch(() => undefined);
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
