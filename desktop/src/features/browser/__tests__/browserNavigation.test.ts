import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { selectActiveWorkbench, useWorkspaceStore } from "../../../stores/workspaceStore";
import { openBrowserTab } from "../openBrowserTab";
import { applyWorkbenchPresentation } from "../../resources/workbenchPresentation";

const originalDesktop = window.dbfoxDesktop;
const native = { open: vi.fn(), close: vi.fn().mockResolvedValue(undefined) };
beforeEach(() => {
  vi.clearAllMocks();
  useWorkspaceStore.setState({ activeProjectId: "p1", mainSurfaceByProject: {}, workbenchByConversation: {} });
  useWorkspaceStore.getState().setProjectActiveConversation("p1", "c1");
  Object.defineProperty(window, "dbfoxDesktop", { configurable: true, value: { browser: native } });
});
afterEach(() => { Object.defineProperty(window, "dbfoxDesktop", { configurable: true, value: originalDesktop }); });

describe("native browser navigation", () => {
  it("acknowledges a webpage only after native creation and scoped tab selection", async () => {
    const scope = useWorkspaceStore.getState().ensureActiveWorkbenchScope();
    native.open.mockResolvedValue({});
    const outcome = await applyWorkbenchPresentation({ invocation_id: "i1", conversation_id: "c1", project_id: "p1",
      url: "http://localhost:5173/", title: "Development", expires_at_ms: Date.now() + 4000 }, scope);
    expect(outcome).toBe("opened");
    expect(native.open).toHaveBeenCalledWith(expect.objectContaining({ url: "http://localhost:5173/", kind: "page" }));
    const active = selectActiveWorkbench(useWorkspaceStore.getState());
    expect(active.tabs.find(tab => tab.viewKey === active.activeViewKey)?.viewType).toBe("core.browser");
    expect(JSON.stringify(active.tabs)).not.toContain("http://localhost");
  });

  it("releases a late native tab after switching away and back during creation", async () => {
    let finish!: (value: unknown) => void;
    native.open.mockReturnValue(new Promise(resolve => { finish = resolve; }));
    const opening = openBrowserTab("http://localhost:5173/");
    const requested = native.open.mock.calls[0][0];
    useWorkspaceStore.getState().setProjectActiveConversation("p1", "c2");
    useWorkspaceStore.getState().setProjectActiveConversation("p1", "c1");
    finish({});
    expect(await opening).toBeNull();
    expect(native.close).toHaveBeenCalledWith(requested.id);
    expect(selectActiveWorkbench(useWorkspaceStore.getState()).tabs).toEqual([]);
  });

  it("does not create a UI success or retry a rejected native open", async () => {
    native.open.mockRejectedValue(new Error("limit"));
    await expect(openBrowserTab("http://localhost:5173/")).rejects.toThrow("limit");
    expect(native.open).toHaveBeenCalledOnce();
    expect(selectActiveWorkbench(useWorkspaceStore.getState()).tabs).toEqual([]);
  });
});
