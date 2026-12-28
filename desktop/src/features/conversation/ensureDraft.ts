import { useConversationStore } from "../../stores/conversationStore";
import { getActiveWorkbenchKey, selectActiveWorkbench, useWorkspaceStore } from "../../stores/workspaceStore";

const draftCreations = new Map<string, Promise<string>>();

export async function ensureDraft(title: string) {
  const state = useWorkspaceStore.getState();
  const existing = selectActiveWorkbench(state).draftConversationId;
  if (existing) return existing;
  const capturedScope = state.ensureActiveWorkbenchScope();
  const capturedKey = getActiveWorkbenchKey(state);
  const pending = draftCreations.get(capturedScope);
  if (pending) return pending;
  const requests = draftCreations;
  const request: Promise<string> = useConversationStore
    .getState()
    .createAndOpenConversation(title)
    .then((detail) => {
      const current = useWorkspaceStore.getState();
      if (current.workbenchByConversation[capturedKey]?.scopeId !== capturedScope)
        throw new Error("草稿已变化，请重新开始。");
      current.setDraftConversationId(detail.id, capturedKey);
      return detail.id;
    })
    .finally(() => {
      if (requests.get(capturedScope) === request) requests.delete(capturedScope);
    });
  requests.set(capturedScope, request);
  return request;
}
