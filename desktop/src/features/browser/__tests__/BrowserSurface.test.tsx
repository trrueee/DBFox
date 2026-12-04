import { StrictMode } from "react";
import { act, cleanup, render } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { BrowserPageState } from "../../../../shared/desktopContract";
import { BrowserSurface } from "../BrowserSurface";

const originalDesktop = window.dbfoxDesktop;
afterEach(() => { cleanup(); Object.defineProperty(window, "dbfoxDesktop", { configurable: true, value: originalDesktop }); });

it("never closes a newer document attachment when an older open reply arrives late", async () => {
  const replies: Array<(state: BrowserPageState) => void> = [];
  const bridge = {
    open: vi.fn(() => new Promise<BrowserPageState>(resolve => replies.push(resolve))),
    close: vi.fn().mockResolvedValue(undefined), place: vi.fn().mockResolvedValue(undefined),
    subscribe: () => () => undefined, onNewTab: () => () => undefined, onShortcut: () => () => undefined,
  };
  Object.defineProperty(window, "dbfoxDesktop", { configurable: true, value: { browser: bridge } });
  const view = render(<StrictMode><BrowserSurface id="html:one" url="dbfox-app://preview/one/index.html" document /></StrictMode>);
  expect(bridge.open).toHaveBeenCalledTimes(2);
  expect(bridge.close).toHaveBeenCalledTimes(1);
  const state: BrowserPageState = { id: "html:one", url: "dbfox-app://preview/one/index.html", title: "Document",
    loading: false, canGoBack: false, canGoForward: false, error: null, errors: [], feedback: null };
  await act(async () => { replies[1](state); });
  await act(async () => { replies[0](state); });
  expect(bridge.close).toHaveBeenCalledTimes(1);
  view.unmount();
  expect(bridge.close).toHaveBeenCalledTimes(2);
});
