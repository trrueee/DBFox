import { beforeEach, describe, expect, it, vi } from "vitest";
import type { BrowserWindow } from "electron";
import { BrowserWorkbench } from "../browserWorkbench";
import { HtmlPreviewDocuments } from "../htmlPreview";

const native = vi.hoisted(() => ({ views: [] as unknown[], permission: vi.fn(), check: vi.fn(), download: vi.fn(), protocol: vi.fn() }));
vi.mock("electron", async () => {
  const { EventEmitter } = await import("node:events");
  class Contents extends EventEmitter {
    id = native.views.length + 30;
    url = "";
    getURL = () => this.url;
    getTitle = () => "Page title";
    isDestroyed = () => false;
    loadURL = vi.fn(async (url: string) => { this.url = url; this.emit("did-start-loading"); });
    setWindowOpenHandler = vi.fn();
    navigationHistory = { canGoBack: vi.fn(() => true), canGoForward: vi.fn(() => false), goBack: vi.fn(), goForward: vi.fn() };
    close = vi.fn(); focus = vi.fn(); stop = vi.fn();
  }
  return { session: { fromPartition: vi.fn(() => ({
    setPermissionRequestHandler: native.permission, setPermissionCheckHandler: native.check,
    on: native.download, removeListener: vi.fn(), protocol: { handle: native.protocol, unhandle: vi.fn() },
  })) }, WebContentsView: class {
    webContents = new Contents();
    setVisible = vi.fn(); setBounds = vi.fn();
    readonly options: unknown;
    constructor(options: unknown) { this.options = options; native.views.push(this); }
  } };
});

function fixture() {
  const window = { isDestroyed: () => false, getContentSize: () => [1000, 700],
    contentView: { addChildView: vi.fn(), removeChildView: vi.fn() },
    webContents: { send: vi.fn(), focus: vi.fn(), isDestroyed: () => false, getZoomFactor: () => 1 },
  };
  const documents = new HtmlPreviewDocuments();
  const browser = new BrowserWorkbench(window as unknown as BrowserWindow, documents, "/guest-only.cjs");
  return { browser, window, documents };
}
type View = { options: { webPreferences: Record<string, unknown> }; setVisible: ReturnType<typeof vi.fn>; setBounds: ReturnType<typeof vi.fn>;
  webContents: { id: number; url: string; emit: (name: string, ...args: unknown[]) => void; loadURL: ReturnType<typeof vi.fn>;
    setWindowOpenHandler: ReturnType<typeof vi.fn>; close: ReturnType<typeof vi.fn>; navigationHistory: { goBack: ReturnType<typeof vi.fn> } } };
const view = () => native.views.at(-1) as View;
beforeEach(() => { native.views.length = 0; vi.clearAllMocks(); });

describe("native workbench browser", () => {
  it("blocks local frame navigation and routes native shortcuts through the trusted Host", () => {
    const { browser, window } = fixture();
    browser.open({ id: "one", url: "https://example.com", kind: "page" });
    browser.place("one", { x: 100, y: 100, width: 600, height: 400 });
    const preventDefault = vi.fn();
    view().webContents.emit("will-frame-navigate", { preventDefault, isMainFrame: false, url: "file:///secret" });
    expect(preventDefault).toHaveBeenCalledOnce();
    view().webContents.emit("before-input-event", { preventDefault }, { type: "keyDown", key: "l", control: true, meta: true });
    expect(window.webContents.send).toHaveBeenCalledWith("dbfox:browser:shortcut", { id: "one", action: "address" });
    expect(window.webContents.focus).toHaveBeenCalledOnce();
    browser.place("one", null);
    window.webContents.send.mockClear();
    view().webContents.emit("before-input-event", { preventDefault }, { type: "keyDown", key: "w", control: true, meta: true });
    expect(window.webContents.send).not.toHaveBeenCalled();
  });
  it("rejects privileged URLs and keeps page code away from application IPC", async () => {
    const { browser } = fixture();
    for (const url of ["file:///C:/secret", "javascript:alert(1)", "dbfox-app://localhost/index.html", "https://user:secret@example.com/"]) {
      expect(() => browser.open({ id: "tab", url, kind: "page" })).toThrow();
    }
    expect(native.views).toHaveLength(0);
    browser.open({ id: "tab", url: "https://example.com", kind: "page" });
    expect(view().options.webPreferences).toMatchObject({ preload: "/guest-only.cjs", sandbox: true, contextIsolation: true,
      nodeIntegration: false, nodeIntegrationInSubFrames: false, webSecurity: true });
    const callback = vi.fn(); native.permission.mock.calls[0][0]({}, "camera", callback);
    expect(callback).toHaveBeenCalledWith(false);
    const preventDefault = vi.fn(); native.download.mock.calls[0][1]({ preventDefault });
    expect(preventDefault).toHaveBeenCalled();
    const respond = native.protocol.mock.calls[0][1];
    expect((await respond(new Request("dbfox-app://localhost/index.html"))).status).toBe(403);
  });

  it("retains native history across tab switches and never reloads on reattachment", () => {
    const { browser } = fixture();
    browser.open({ id: "one", url: "https://example.com/one", kind: "page" });
    const first = view();
    first.webContents.emit("did-navigate", {}, "https://example.com/two");
    browser.place("one", { x: 600, y: 100, width: 500, height: 800 });
    expect(first.setBounds).toHaveBeenLastCalledWith({ x: 600, y: 100, width: 400, height: 600 });
    browser.place("one", null);
    expect(browser.open({ id: "one", url: "about:blank", kind: "page" }).url).toBe("https://example.com/two");
    expect(first.webContents.loadURL).toHaveBeenCalledTimes(1);
    browser.command("one", "back"); expect(first.webContents.navigationHistory.goBack).toHaveBeenCalledOnce();
    browser.open({ id: "two", url: "https://example.com", kind: "page" });
    browser.retainTabs(["two"]);
    expect(first.webContents.close).toHaveBeenCalledWith({ waitForBeforeUnload: false });
  });

  it("accepts bounded feedback only from an issued document's own main frame", () => {
    const { browser, documents, window } = fixture();
    const document = documents.create("<p>report</p>");
    browser.open({ id: "doc", url: document.url, kind: "document" });
    browser.feedback(999, true, "forged"); browser.feedback(view().webContents.id, false, "subframe");
    expect(browser.command("doc", "focus").feedback).toBeNull();
    browser.feedback(view().webContents.id, true, "chosen row");
    expect(browser.command("doc", "focus").feedback).toBe("chosen row");
    expect(window.webContents.send).toHaveBeenCalled();
    view().webContents.url = "https://example.com";
    browser.feedback(view().webContents.id, true, "remote injection");
    expect(browser.command("doc", "focus").feedback).toBe("chosen row");
  });

  it("collects bounded real browser errors without interpreting them as commands", () => {
    const { browser } = fixture();
    browser.open({ id: "one", url: "https://example.com", kind: "page" });
    for (let i = 0; i < 12; i++) view().webContents.emit("console-message", { level: "error", message: `error-${i} ${"x".repeat(2000)}` });
    const state = browser.command("one", "focus");
    expect(state.errors).toHaveLength(8); expect(state.errors[0]).toHaveLength(1000);
    expect(view().webContents.loadURL).toHaveBeenCalledTimes(1);
    browser.clear(); expect(view().webContents.close).toHaveBeenCalledOnce();
  });
});
