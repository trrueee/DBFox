import { selectActiveWorkbenchScopeId, useWorkspaceStore } from "../../stores/workspaceStore";
import { CORE_DOCK_VIEW_TYPES } from "../dlc/coreContributionIds";

/** Scoped presentation: URLs stay in Main, not the durable workspace layout. */
export async function openBrowserTab(url = "about:blank"): Promise<string | null> {
  const state = useWorkspaceStore.getState();
  const scope = state.ensureActiveWorkbenchScope(), projectId = state.activeProjectId;
  const id = `browser:${crypto.randomUUID()}`;
  const browser = window.dbfoxDesktop?.browser;
  let stale = false;
  const unsubscribe = useWorkspaceStore.subscribe(current => {
    if (current.activeProjectId !== projectId || selectActiveWorkbenchScopeId(current) !== scope) stale = true;
  });
  try {
    if (browser) await browser.open({ id, url, kind: "page" });
    const current = useWorkspaceStore.getState();
    if (stale || current.activeProjectId !== projectId || selectActiveWorkbenchScopeId(current) !== scope) {
      await browser?.close(id); return null;
    }
    current.openDockTab({ viewKey: id, viewType: CORE_DOCK_VIEW_TYPES.browser,
      title: "新标签页", closeable: true, projectId, stateKey: id });
    return id;
  } finally {
    unsubscribe();
  }
}
