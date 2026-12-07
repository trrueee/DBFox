import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FileContent } from "../FileContent";
import type { BrowserPageState } from "../../../../shared/desktopContract";

const originalDesktop = window.dbfoxDesktop;
let receive: (state: BrowserPageState) => void;
const browser = {
  open: vi.fn(async ({ id, url }: { id: string; url: string }): Promise<BrowserPageState> => ({
    id, url, title: "Page", loading: false, canGoBack: false, canGoForward: false, error: null, errors: [], feedback: null,
  })),
  close: vi.fn().mockResolvedValue(undefined), place: vi.fn().mockResolvedValue(undefined), command: vi.fn(),
  subscribe: vi.fn((listener: typeof receive) => { receive = listener; return () => undefined; }),
  onNewTab: vi.fn(() => () => undefined), onShortcut: vi.fn(() => () => undefined),
};
beforeEach(() => { vi.clearAllMocks(); Object.defineProperty(window, "dbfoxDesktop", { configurable: true, value: { browser } }); });
afterEach(() => { cleanup(); Object.defineProperty(window, "dbfoxDesktop", { configurable: true, value: originalDesktop }); });
const preview = vi.hoisted(() => ({ create: vi.fn(), release: vi.fn().mockResolvedValue(undefined) }));
vi.mock("../../../lib/desktopHost", () => ({ createDesktopHtmlPreview: preview.create, releaseDesktopHtmlPreview: preview.release }));

describe("read-only file viewing", () => {
  it("opens Markdown as a document and switches the same content to source and split", () => {
    render(<FileContent name="docs/guide.md" content={'# 项目说明\n\n这里是 **正文**。'} />);
    expect(screen.getByRole("heading", { name: "项目说明" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "源码" }));
    expect(screen.queryByRole("heading")).toBeNull();
    expect(screen.getByText("# 项目说明")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "分栏" }));
    expect(screen.getByRole("heading", { name: "项目说明" })).toBeTruthy();
    expect(screen.getByText("# 项目说明")).toBeTruthy();
    expect(screen.queryByRole("textbox")).toBeNull();
  });

  it("highlights Python with the official grammar and forwards the context action", async () => {
    const onAsk = vi.fn();
    const view = render(<FileContent name="main.py" content={'def greet():\n    return "hello"'} onAsk={onAsk} />);
    await waitFor(() => expect(view.container.querySelector(".tok-keyword")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "加入对话" }));
    expect(onAsk).toHaveBeenCalledOnce();
    expect(view.container.querySelector("[contenteditable]" )).toBeNull();
  });

  it("opens HTML in a native browser and keeps its source inert in the Host", async () => {
    preview.create.mockResolvedValue({ id: "preview-one", url: "dbfox-app://preview/preview-one/index.html" });
    const view = render(<FileContent name="page.html" content={'<script>window.fileExecuted = true</script><h1>文件标题</h1>'} />);
    await screen.findByRole("region", { name: "page.html 浏览器" });
    await waitFor(() => expect(browser.open).toHaveBeenCalledWith({ id: "html:preview-one", url: "dbfox-app://preview/preview-one/index.html", kind: "document" }));
    expect(view.container.querySelector("iframe")).toBeNull();
    expect(view.container.querySelector("script")).toBeNull();
    expect(screen.queryByRole("heading")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "源码" }));
    expect(screen.queryByRole("region", { name: "page.html 浏览器" })).toBeNull();
    expect(browser.close).toHaveBeenCalledWith("html:preview-one");
    expect(screen.getByText(/window.fileExecuted/)).toBeTruthy();
  });

  it("does not execute partial HTML or submit page feedback automatically", async () => {
    preview.create.mockClear().mockResolvedValue({ id: "feedback-view", url: "dbfox-app://preview/feedback-view/index.html" });
    const onAsk = vi.fn();
    const view = render(<FileContent name="report.html" content="<p>report</p>" complete={false} onAsk={onAsk} />);
    expect(preview.create).not.toHaveBeenCalled();
    expect(screen.getByText(/内容尚未完整读取/)).toBeTruthy();
    view.rerender(<FileContent name="report.html" content="<p>report</p>" complete onAsk={onAsk} />);
    await screen.findByRole("region", { name: "report.html 浏览器" });
    fireEvent(window, new MessageEvent("message", { source: window, origin: "null", data: { type: "dbfox.preview.feedback", id: "feedback-view", text: "spoofed" } }));
    expect(screen.queryByLabelText("页面反馈")).toBeNull();
    const state = await browser.open.mock.results.at(-1)!.value;
    act(() => receive({ ...state, id: "wrong-page", feedback: "spoofed" }));
    expect(screen.queryByLabelText("页面反馈")).toBeNull();
    act(() => receive({ ...state, feedback: "请继续分析所选商品" }));
    expect(onAsk).not.toHaveBeenCalled();
    fireEvent.click(await screen.findByRole("button", { name: "将此选择加入对话" }));
    expect(onAsk).toHaveBeenCalledWith("请继续分析所选商品");
    view.unmount();
    await waitFor(() => expect(preview.release).toHaveBeenCalledWith("feedback-view"));
  });

  it("shows project HTML as source until the user explicitly opens the webpage", async () => {
    preview.create.mockResolvedValue({ id: "project-page", url: "dbfox-app://preview/project-page/index.html" });
    const content = "<h1>Project page</h1>";
    const view = render(<FileContent name="project.html" content={content} complete={false} htmlSourceByDefault />);
    view.rerender(<FileContent name="project.html" content={content} htmlSourceByDefault />);
    expect(screen.getByRole("region", { name: "project.html 源码" })).toBeTruthy();
    expect(preview.create).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "网页" }));
    await screen.findByRole("region", { name: "project.html 浏览器" });
    expect(preview.create).toHaveBeenCalledOnce();
  });
});
