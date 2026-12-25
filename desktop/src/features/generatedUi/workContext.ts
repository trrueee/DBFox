import { selectActiveConversationId, selectActiveWorkbench, useWorkspaceStore } from "../../stores/workspaceStore";

// Keep only live, mounted projections. No rows, browser heaps or project-wide history.
type View = {
  session?: string; project: string; tab?: string; path?: string;
  read: () => Record<string, unknown>;
};
const mounted = new Map<HTMLElement, View>();
let focused: HTMLElement | undefined;

// A newly selected dock tab takes precedence over an older inline interaction.
useWorkspaceStore.subscribe((next, previous) => {
  if (next.activeProjectId !== previous.activeProjectId ||
      selectActiveConversationId(next) !== selectActiveConversationId(previous) ||
      selectActiveWorkbench(next).activeViewKey !== selectActiveWorkbench(previous).activeViewKey ||
      selectActiveWorkbench(next).open !== selectActiveWorkbench(previous).open) focused = undefined;
});

export function trackView(element: HTMLElement, view: View) {
  const focus = () => { focused = element; };
  const frameFocus = () => {
    // Chromium may move activeElement after the parent window loses focus.
    queueMicrotask(() => {
      if (mounted.has(element) && document.activeElement instanceof HTMLIFrameElement &&
          element.contains(document.activeElement)) focus();
    });
  };
  element.addEventListener("pointerdown", focus, true);
  element.addEventListener("focusin", focus);
  window.addEventListener("blur", frameFocus);
  mounted.set(element, view);
  return () => {
    mounted.delete(element);
    if (focused === element) focused = undefined;
    element.removeEventListener("pointerdown", focus, true);
    element.removeEventListener("focusin", focus);
    window.removeEventListener("blur", frameFocus);
  };
}

export function summarizeState(values: Record<string, unknown>) {
  let budget = 2400;
  const result: Record<string, unknown> = Object.create(null);
  const omitted: string[] = [];
  for (const [key, value] of Object.entries(values)) {
    if (/password|token|secret|credential|api_?key|dsn/i.test(key)) continue;
    if (budget <= 0) break;
    if (key.length > 96 || value === undefined) continue;
    const size = JSON.stringify(value).length + key.length;
    if (size > budget || (Array.isArray(value) && (value.length > 12 || value.some(v => v && typeof v === "object")))
      || (value && !Array.isArray(value) && typeof value === "object")) {
      if (omitted.length < 12) omitted.push(key);
      continue;
    }
    result[key] = value;
    budget -= size;
  }
  return { parameters: result, ...(omitted.length ? { omitted_parameters: omitted } : {}) };
}

export function currentWork(session: string, project?: string | null) {
  const workspace = useWorkspaceStore.getState();
  if (!project || workspace.activeProjectId !== project || selectActiveConversationId(workspace) !== session) return;
  const dock = selectActiveWorkbench(workspace);
  const tab = dock.open ? dock.tabs.find(t => t.viewKey === dock.activeViewKey) : undefined;
  if ((tab?.sessionId && tab.sessionId !== session) || (tab?.projectId && tab.projectId !== project)) return;
  const object = tab?.target?.type === "object" ? tab.target.object : undefined;
  const file = object?.kind === "dbfox.workspace.file" ? object.id : undefined;
  let active: View | undefined;
  for (const [element, view] of mounted) {
    if (!element.isConnected || view.project !== project || (view.session && view.session !== session)) continue;
    if (view.tab || view.path) {
      if (!tab || (view.tab ? view.tab !== tab.viewKey : file !== view.path)) continue;
      active ??= view;
    } else if (element !== focused) continue;
    if (element === focused) return view.read();
  }
  if (active) return active.read();
  if (!tab) return;
  return { title: tab.title.slice(0,160), kind: tab.viewType, file,
    object: object && {kind:object.kind, id:object.id, version:object.version},
    artifact_id: tab.target?.type === "artifact" ? tab.target.id : undefined };
}
