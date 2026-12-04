import { BrowserSurface } from "./BrowserSurface";
import { selectActiveWorkbench, selectActiveWorkbenchScopeId, useWorkspaceStore } from "../../stores/workspaceStore";
import type { WorkspaceDockTab } from "../../types/workspace";

export function BrowserDock({ tab }: { tab: WorkspaceDockTab }) {
  const projectId = useWorkspaceStore(s => s.activeProjectId);
  const scopeId = useWorkspaceStore(selectActiveWorkbenchScopeId);
  return <BrowserSurface id={tab.viewKey} url="about:blank" onAsk={message => {
    const current = useWorkspaceStore.getState();
    if (current.activeProjectId !== projectId || selectActiveWorkbenchScopeId(current) !== scopeId) return;
    const draft = selectActiveWorkbench(current).draftInput ?? "";
    current.setDraftInput(`${draft}${draft ? "\n\n" : ""}${message}`);
  }} onTitle={title => {
    if (title !== tab.title) useWorkspaceStore.getState().updateDockTab(tab.viewKey, { title: title.slice(0, 180) });
  }} />;
}
