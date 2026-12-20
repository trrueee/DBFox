import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { ArrowLeftIcon, ArrowRightIcon, ArrowsClockwiseIcon, InfoIcon, GlobeSimpleIcon, XIcon } from "@/components/icons";
import { Button } from "../../components/ui";
import type { BrowserCommand, BrowserPageState } from "../../../shared/desktopContract";
import { useWorkspaceStore } from "../../stores/workspaceStore";
import { openBrowserTab } from "./openBrowserTab";
import "./browser.css";

function addressUrl(value: string): string {
  const input = value.trim();
  const url = new URL(/^[a-z][a-z\d+.-]*:\/\//i.test(input) || input === "about:blank"
    ? input : /^(localhost|127\.\d+\.\d+\.\d+|\[::1\])(?::|\/|$)/i.test(input) ? `http://${input}` : `https://${input}`);
  if (url.href === "about:blank") return url.href;
  if (!["https:", "http:"].includes(url.protocol) || url.username || url.password) throw new Error("请输入 HTTP(S) 网页地址");
  return url.href;
}

/** Main owns the page and history; React owns only this viewport and toolbar. */
export function BrowserSurface({ id, url, name, document = false, onAsk, onTitle, onParameters, controls }: {
  id: string; url: string; name?: string; document?: boolean;
  onAsk?: (message: string) => void; onTitle?: (title: string) => void;
  onParameters?: (message: string) => void;
  controls?: ReactNode;
}) {
  const bridge = window.dbfoxDesktop?.browser;
  const viewport = useRef<HTMLDivElement>(null);
  const address = useRef<HTMLInputElement>(null);
  const onTitleRef = useRef(onTitle);
  useEffect(() => { onTitleRef.current = onTitle; }, [onTitle]);
  const [state, setState] = useState<BrowserPageState>();
  const [input, setInput] = useState("");
  const [failure, setFailure] = useState("");
  const [problems, setProblems] = useState(false);
  const [ready, setReady] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const settingsOpen = useWorkspaceStore(s => s.settingsOpen || s.projectCreateOpen);

  useEffect(() => {
    const focusAddress = () => { address.current?.focus(); address.current?.select(); };
    const unsubscribe = bridge?.onShortcut(request => { if (request.id === id && request.action === "address") focusAddress(); });
    const keydown = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "l") { event.preventDefault(); focusAddress(); }
    };
    window.addEventListener("keydown", keydown);
    return () => { unsubscribe?.(); window.removeEventListener("keydown", keydown); };
  }, [bridge, id]);

  useEffect(() => {
    if (!bridge) return;
    let cancelled = false;
    const receive = (next: BrowserPageState) => {
      if (cancelled || next.id !== id) return;
      setState(next);
      if (window.document.activeElement !== address.current) setInput(next.url.startsWith("dbfox-app:") ? name ?? "HTML 文档" : next.url === "about:blank" ? "" : next.url);
      onTitleRef.current?.(next.url === "about:blank" ? "新标签页" : next.title);
    };
    const unsubscribe = bridge.subscribe(receive);
    const unsubscribeOpen = bridge.onNewTab(request => {
      if (request.parentId === id) void openBrowserTab(request.url).catch(() => setFailure("无法打开新的网页标签。"));
    });
    void bridge.open({ id, url, kind: document ? "document" : "page" }).then(next => {
      // Cleanup already queued release after open on the ordered IPC channel.
      // A late reply must not close a newer attachment with the same document ID.
      if (cancelled) return;
      receive(next); setReady(true);
      if (next.url === "about:blank") address.current?.focus();
    }).catch(() => { if (!cancelled) setFailure("网页暂时无法打开，可以重试或重新打开标签。"); });
    return () => {
      cancelled = true; unsubscribe(); unsubscribeOpen();
      if (document) void bridge.close(id).catch(() => undefined);
      else void bridge.place(id, null).catch(() => undefined);
    };
  }, [attempt, bridge, document, id, name, url]);

  useLayoutEffect(() => {
    if (!bridge || !ready || !viewport.current) return;
    const element = viewport.current;
    let pending = 0, last = "", disposed = false;
    const position = () => {
      pending = 0;
      const rect = element.getBoundingClientRect();
      const blocked = settingsOpen || state?.error || state?.url === "about:blank" || window.document.hidden || !rect.width || !rect.height
        || element.closest("[inert],[hidden],[aria-hidden='true']")
        || [...window.document.querySelectorAll("dialog[open],[role='dialog'],[role='alertdialog'],[role='menu']")].some(node => node.getClientRects().length > 0);
      const bounds = blocked ? null : { x: rect.x, y: rect.y, width: rect.width, height: rect.height };
      const key = JSON.stringify(bounds);
      if (last !== key) {
        last = key;
        void bridge.place(id, bounds).catch(() => { if (!disposed && bounds) setFailure("无法显示网页，请重新打开标签。"); });
      }
    };
    const schedule = () => { if (!pending) pending = requestAnimationFrame(position); };
    const resize = new ResizeObserver(schedule); resize.observe(element);
    const overlays = new MutationObserver(schedule);
    overlays.observe(window.document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ["open", "inert", "hidden", "aria-hidden", "data-state"] });
    window.addEventListener("resize", schedule);
    window.addEventListener("scroll", schedule, true);
    window.document.addEventListener("visibilitychange", schedule);
    position();
    return () => {
      disposed = true;
      resize.disconnect(); overlays.disconnect(); cancelAnimationFrame(pending);
      window.removeEventListener("resize", schedule); window.removeEventListener("scroll", schedule, true);
      window.document.removeEventListener("visibilitychange", schedule);
      void bridge.place(id, null).catch(() => undefined);
    };
  }, [bridge, id, ready, settingsOpen, state?.error, state?.url]);

  const command = async (action: BrowserCommand, nextUrl?: string) => {
    setFailure("");
    try { if (bridge) setState(await bridge.command(id, action, nextUrl)); }
    catch { setFailure("操作未完成，请检查地址后重试。"); }
  };
  const errorCount = state?.errors.length ?? 0;
  return <section className="browser-surface" aria-label={name ? `${name} 浏览器` : "网页浏览器"}>
    <form className="browser-toolbar" onSubmit={event => {
      event.preventDefault();
      try {
        const local = state?.url.startsWith("dbfox-app:") && input === name;
        void command(local ? "reload" : "navigate", local ? undefined : addressUrl(input));
        address.current?.blur();
      }
      catch (error) { setFailure(error instanceof Error ? error.message : "网页地址无效"); }
    }}>
      <Button variant="ghost" size="icon-sm" type="button" aria-label="后退" title="后退" disabled={!state?.canGoBack} onClick={() => void command("back")}><ArrowLeftIcon size={16} /></Button>
      <Button variant="ghost" size="icon-sm" type="button" aria-label="前进" title="前进" disabled={!state?.canGoForward} onClick={() => void command("forward")}><ArrowRightIcon size={16} /></Button>
      <Button variant="ghost" size="icon-sm" type="button" aria-label={state?.loading ? "停止加载" : "重新加载"} title={state?.loading ? "停止加载" : "重新加载"} disabled={!ready} onClick={() => void command(state?.loading ? "stop" : "reload")}>
        {state?.loading ? <XIcon size={16} /> : <ArrowsClockwiseIcon size={16} />}
      </Button>
      <label className="browser-address"><GlobeSimpleIcon size={14} aria-hidden="true" /><input ref={address} aria-label="网页地址" placeholder="输入网址或 localhost 地址" value={input}
        onFocus={event => event.currentTarget.select()} onChange={event => setInput(event.target.value)} disabled={!bridge} spellCheck={false} autoComplete="off" /></label>
      <Button variant="ghost" size="icon-sm" type="button" aria-label="页面问题" title="页面问题" aria-pressed={problems} onClick={() => setProblems(value => !value)}>
        <InfoIcon size={16} /><span className="browser-error-dot" hidden={!errorCount} />
      </Button>
      {controls}
    </form>
    {state?.loading && <div className="browser-loading" role="progressbar" aria-label="正在加载网页" />}
    {failure && <div role="alert" className="browser-notice">{failure}{!ready && <Button variant="ghost" size="sm" onClick={() => { setFailure(""); setAttempt(value => value + 1); }}>重试</Button>}</div>}
    {problems && <aside className="browser-problems" aria-label="页面诊断">
      <strong>{errorCount ? `${errorCount} 条页面错误` : "没有捕获到页面错误"}</strong>
      {state?.errors.map((message, index) => <pre key={index}>{message}</pre>)}
      {errorCount && onAsk ? <Button variant="ghost" size="sm" onClick={() => onAsk(`页面：${document ? name : state?.url}\n页面运行错误：\n${state?.errors.join("\n").slice(0, 3600)}`)}>将错误加入对话</Button> : null}
    </aside>}
    <div className="browser-viewport" ref={viewport} role="region" aria-label="网页内容">
      {!bridge ? <div className="browser-empty"><GlobeSimpleIcon size={22} /><h3>在桌面客户端浏览网页</h3><p>当前运行环境没有原生浏览器。</p></div>
        : state?.error ? <div className="browser-empty" role="alert"><h3>页面暂时无法打开</h3><p>{state.error}</p><Button variant="secondary" onClick={() => void command("reload")}>重新加载</Button></div>
          : state?.url === "about:blank" ? <div className="browser-empty"><GlobeSimpleIcon size={22} /><h3>打开一个网页</h3><p>在地址栏输入网址，也可以打开本机开发服务。</p></div> : null}
    </div>
    {state?.feedback && (onAsk || onParameters) && <aside className="browser-feedback" aria-label="页面反馈"><p>{state.feedback}</p>
      {onParameters && state.feedback.trimStart().startsWith("{") && <Button variant="ghost" size="sm" onClick={() => onParameters(state.feedback!)}>应用这些参数</Button>}
      {onAsk && <Button variant="ghost" size="sm" onClick={() => onAsk(state.feedback!)}>将此选择加入对话</Button>}</aside>}
  </section>;
}
