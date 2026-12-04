import { useEffect } from "react";
import {
  selectActiveDockTabs,
  useWorkspaceStore,
} from "../../stores/workspaceStore";
import { useConversationStore } from "../../stores/conversationStore";
import { openArtifactsDock } from "../../stores/artifactDockStore";

/**
 * Product-level Dock bootstrap:
 * Projects durable backend Dock state into the active workspace and ensures
 * the Core-owned Artifacts overview tab exists for the active conversation.
 */
export function useProductDockBootstrap(activeConversationId: string | null) {
  const dockTabs = useWorkspaceStore(selectActiveDockTabs);
  const syncSessionDock = useWorkspaceStore((state) => state.syncSessionDock);
  const detail = useConversationStore((state) => (
    activeConversationId ? state.detailById[activeConversationId] : undefined
  ));

  useEffect(() => {
    if (activeConversationId && detail?.dock && (detail.dock.surfaces?.length ?? 0) > 0) {
      syncSessionDock(activeConversationId, detail.dock, detail.project_id);
    }
  }, [activeConversationId, detail?.dock, detail?.project_id, syncSessionDock]);

  // 当前对话保证有「✦ 工件」Tab，但不抢走用户当前打开的 Tab。
  useEffect(() => {
    if (
      activeConversationId
      && !dockTabs.some(
        (tab) =>
          tab.viewType === "core.artifacts"
          && tab.target?.type === "conversation"
          && tab.target.id === activeConversationId,
      )
    ) {
      openArtifactsDock(activeConversationId, false);
    }
  }, [activeConversationId, dockTabs]);
}
