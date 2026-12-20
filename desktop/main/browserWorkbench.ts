import { WebContentsView, session, type BrowserWindow } from "electron";
import type { BrowserBounds, BrowserCommand, BrowserOpenRequest, BrowserPageState } from "../shared/desktopContract";
import { DESKTOP_CHANNELS } from "../shared/desktopContract";
import type { HtmlPreviewDocuments } from "./htmlPreview";

type Page = { view: WebContentsView; kind: BrowserOpenRequest["kind"]; state: BrowserPageState };
const MAX_PAGES = 16;

/** Native content surfaces only. This service neither grants nor executes Agent actions. */
export class BrowserWorkbench {
  private readonly pages = new Map<string, Page>();
  private readonly browserSession = session.fromPartition("dbfox-workbench-browser");
  private visibleId: string | null = null;
  private readonly window: BrowserWindow;
  private readonly documents: HtmlPreviewDocuments;
  private readonly guestPreload: string;
  private readonly denyDownload = (event: Electron.Event) => event.preventDefault();

  constructor(window: BrowserWindow, documents: HtmlPreviewDocuments, guestPreload: string) {
    this.window = window; this.documents = documents; this.guestPreload = guestPreload;
    this.browserSession.setPermissionRequestHandler((_contents, _permission, callback) => callback(false));
    this.browserSession.setPermissionCheckHandler(() => false);
    this.browserSession.on("will-download", this.denyDownload);
    // The browser partition can read issued HTML buffers, never the application bundle or DLC assets.
    this.browserSession.protocol.handle("dbfox-app", request => documents.handles(request.url)
      ? documents.respond(request) : new Response(null, { status: 403 }));
  }

  private checkedUrl(raw: unknown): string {
    if (typeof raw !== "string" || raw.length > 4096) throw new Error("网页地址无效");
    const url = new URL(raw);
    if (url.username || url.password) throw new Error("请使用不含用户名和密码的网页地址");
    if (["http:", "https:"].includes(url.protocol) || url.href === "about:blank" || this.documents.hasUrl(url.href)) return url.href;
    throw new Error("仅支持 HTTP(S) 网页或已授权的 HTML 文档");
  }

  open(request: BrowserOpenRequest): BrowserPageState {
    if (!request || typeof request.id !== "string" || !/^[\w:.-]{1,200}$/.test(request.id)
      || !["page", "document"].includes(request.kind)) throw new Error("浏览器标签无效");
    const url = this.checkedUrl(request.url);
    const offline = this.documents.isOfflineApp(url);
    const existing = this.pages.get(request.id);
    if (existing) return this.snapshot(request.id);
    if (this.pages.size >= MAX_PAGES) throw new Error("请先关闭一个网页标签");
    const view = new WebContentsView({ webPreferences: {
      session: this.browserSession, preload: this.guestPreload, sandbox: true,
      contextIsolation: true, nodeIntegration: false, nodeIntegrationInSubFrames: false,
      webSecurity: true, allowRunningInsecureContent: false, safeDialogs: true, plugins: true,
    } });
    const page: Page = { view, kind: request.kind, state: {
      id: request.id, url, title: "新标签页", loading: false, canGoBack: false,
      canGoForward: false, error: null, errors: [], feedback: null,
    } };
    this.pages.set(request.id, page);
    const contents = view.webContents;
    view.setVisible(false);
    this.window.contentView.addChildView(view);
    contents.setWindowOpenHandler(({ url: next }) => {
      if (offline) return { action: "deny" };
      try {
        const approved = this.checkedUrl(next);
        if (this.visibleId === request.id && /^https?:/.test(approved)) {
          this.window.webContents.send(DESKTOP_CHANNELS.browserNewTab, { parentId: request.id, url: approved });
        }
      } catch { /* No OS protocol handlers or arbitrary local pages. */ }
      return { action: "deny" };
    });
    contents.on("will-navigate", (event, next) => {
      if (offline) { event.preventDefault(); return; }
      try { this.checkedUrl(next); } catch { event.preventDefault(); }
    });
    contents.on("will-redirect", (event, next) => {
      if (offline) { event.preventDefault(); return; }
      try { this.checkedUrl(next); } catch { event.preventDefault(); }
    });
    contents.on("will-frame-navigate", event => {
      if (offline) { event.preventDefault(); return; }
      try {
        if (event.isMainFrame) this.checkedUrl(event.url);
        else if (!["http:", "https:", "data:", "blob:", "about:"].includes(new URL(event.url).protocol)) event.preventDefault();
      } catch { event.preventDefault(); }
    });
    contents.on("before-input-event", (event, input) => {
      if (input.type !== "keyDown" || this.visibleId !== request.id) return;
      const key = input.key.toLowerCase(), primary = process.platform === "darwin" ? input.meta : input.control;
      if (primary && !input.alt && ["l", "t", "w", "r"].includes(key)) {
        event.preventDefault();
        if (key !== "r") this.window.webContents.focus();
        if (key === "t") this.window.webContents.send(DESKTOP_CHANNELS.browserNewTab, { parentId: request.id, url: "about:blank" });
        else if (key === "r") this.command(request.id, "reload");
        else this.window.webContents.send(DESKTOP_CHANNELS.browserShortcut, { id: request.id, action: key === "l" ? "address" : "close" });
      } else if (input.alt && ["arrowleft", "arrowright"].includes(key)) {
        event.preventDefault(); this.command(request.id, key === "arrowleft" ? "back" : "forward");
      }
    });
    contents.on("will-attach-webview", event => event.preventDefault());
    contents.on("did-start-loading", () => { page.state.loading = true; page.state.error = null; this.publish(request.id); });
    contents.on("did-stop-loading", () => { page.state.loading = false; this.publish(request.id); });
    contents.on("did-navigate", (_event, committed) => { page.state.url = committed; this.publish(request.id); });
    contents.on("did-navigate-in-page", (_event, committed, isMainFrame) => { if (isMainFrame) { page.state.url = committed; this.publish(request.id); } });
    contents.on("page-title-updated", () => this.publish(request.id));
    contents.on("did-fail-load", (_event, code, _description, _url, isMainFrame) => {
      if (!isMainFrame || code === -3) return;
      page.state.error = `页面加载失败（${code}）`; page.state.loading = false; this.publish(request.id);
    });
    contents.on("console-message", details => {
      if (details.level !== "error") return;
      page.state.errors = [...page.state.errors, details.message.slice(0, 1000)].slice(-8);
      this.publish(request.id);
    });
    contents.on("render-process-gone", () => {
      page.state.error = "页面进程已停止，可以重新加载。"; page.state.loading = false; this.publish(request.id);
    });
    this.navigate(request.id, url);
    return this.snapshot(request.id);
  }

  private page(id: string): Page {
    const page = this.pages.get(id);
    if (!page || page.view.webContents.isDestroyed()) throw new Error("网页标签已关闭");
    return page;
  }

  private snapshot(id: string): BrowserPageState {
    const page = this.page(id), contents = page.view.webContents;
    return { ...page.state,
      title: contents.getTitle() || page.state.title,
      canGoBack: contents.navigationHistory.canGoBack(), canGoForward: contents.navigationHistory.canGoForward(),
      errors: [...page.state.errors] };
  }

  private publish(id: string): void {
    if (!this.pages.has(id) || this.window.isDestroyed() || this.window.webContents.isDestroyed()) return;
    this.window.webContents.send(DESKTOP_CHANNELS.browserState, this.snapshot(id));
  }

  private navigate(id: string, raw: string): void {
    const url = this.checkedUrl(raw), page = this.page(id);
    page.state.url = url; page.state.loading = true; page.state.error = null; page.state.errors = []; page.state.feedback = null;
    void page.view.webContents.loadURL(url).catch(() => {
      if (!this.pages.has(id)) return;
      page.state.loading = false; page.state.error ??= "页面暂时无法打开，可以检查地址后重试。"; this.publish(id);
    });
  }

  command(id: string, command: BrowserCommand, url?: string): BrowserPageState {
    const contents = this.page(id).view.webContents;
    switch (command) {
      case "navigate": this.navigate(id, url ?? ""); break;
      case "back": if (contents.navigationHistory.canGoBack()) contents.navigationHistory.goBack(); break;
      case "forward": if (contents.navigationHistory.canGoForward()) contents.navigationHistory.goForward(); break;
      case "reload": this.navigate(id, this.page(id).state.url); break;
      case "stop": contents.stop(); this.page(id).state.loading = false; this.publish(id); break;
      case "focus": contents.focus(); break;
      default: throw new Error("浏览器操作无效");
    }
    return this.snapshot(id);
  }

  place(id: string, bounds: BrowserBounds | null): void {
    const page = this.page(id);
    if (bounds === null) {
      page.view.setVisible(false);
      if (this.visibleId === id) this.visibleId = null;
      return;
    }
    if (![bounds.x, bounds.y, bounds.width, bounds.height].every(Number.isFinite)) throw new Error("网页位置无效");
    const [width, height] = this.window.getContentSize(), scale = this.window.webContents.getZoomFactor();
    const x = Math.max(0, Math.round(bounds.x * scale)), y = Math.max(0, Math.round(bounds.y * scale));
    const clipped = { x, y, width: Math.max(0, Math.min(Math.round((bounds.x + bounds.width) * scale), width) - x),
      height: Math.max(0, Math.min(Math.round((bounds.y + bounds.height) * scale), height) - y) };
    this.hide();
    page.view.setBounds(clipped); page.view.setVisible(clipped.width > 0 && clipped.height > 0);
    this.visibleId = id;
  }

  feedback(senderId: number, isMainFrame: boolean, value: unknown): void {
    if (!isMainFrame || typeof value !== "string" || !value.trim() || value.length > 4000) return;
    for (const [id, page] of this.pages) if (page.view.webContents.id === senderId
      && this.documents.hasUrl(page.view.webContents.getURL())) {
      page.state.feedback = value; this.publish(id); return;
    }
  }

  retainTabs(ids: unknown): void {
    if (!Array.isArray(ids) || ids.length > 200 || ids.some(id => typeof id !== "string")) throw new Error("网页标签列表无效");
    const retained = new Set(ids);
    for (const [id, page] of this.pages) if (page.kind === "page" && !retained.has(id)) this.close(id);
  }

  hide(): void { for (const page of this.pages.values()) page.view.setVisible(false); this.visibleId = null; }
  close(id: string): void {
    const page = this.pages.get(id); if (!page) return;
    this.pages.delete(id); if (this.visibleId === id) this.visibleId = null;
    if (!this.window.isDestroyed()) this.window.contentView.removeChildView(page.view);
    if (!page.view.webContents.isDestroyed()) page.view.webContents.close({ waitForBeforeUnload: false });
  }
  clear(): void { for (const id of this.pages.keys()) this.close(id); }
  dispose(): void {
    this.clear();
    this.browserSession.removeListener("will-download", this.denyDownload);
    this.browserSession.protocol.unhandle("dbfox-app");
  }
}
