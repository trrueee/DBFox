import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Button } from "../../components/ui";
import guest from "./guest.js?raw";
import type { State, Values } from "./template";
import type { PreviewAction } from "../../lib/api/generated/types.gen";

export type SourceInfo = { delivery: "sample" | "page" | "complete"; fingerprint?: string; observedAt?: string; status: "review" | "ready" | "unloaded" | "loading" | "error"; version?: string | number;
  total?: number; page?: number; complete?: boolean; offset?: number; returned?: number };
type Input = { state: State; data: Record<string, Values[]>; sources: Record<string, SourceInfo> };
type Props = { body: string; title: string; inline: boolean; height?: number; vega: boolean; input: Input;
  preview?: { actions: PreviewAction[]; finish: (report: string) => void };
  patch: (message: string) => void; ask?: (text: string) => void; repair?: (text: string) => void;
  read: (alias: string, page?: number) => void };

function diagnostic(code: unknown) {
  switch (code) {
    case "eval": return "应用尝试动态执行代码。请用事件监听和普通函数替代 eval 或 Function 构造器。";
    case "syntax": return "应用脚本有语法错误，请检查括号、引号和脚本是否完整。";
    case "reference": return "应用引用了未定义的变量，请检查名称和初始化顺序。";
    case "missing": return "应用访问了空值，请检查页面元素是否存在、数据是否已加载。";
    default: return "应用脚本运行失败，请检查源码。";
  }
}

function theme() {
  const root = document.documentElement;
  const style = getComputedStyle(root);
  const token = (name: string) => style.getPropertyValue("--" + name).trim();
  return { "--scheme": root.dataset.theme === "dark" ? "dark" : "light",
    "--ink": token("color-text-primary"), "--muted": token("color-text-secondary"),
    "--accent": token("color-primary"), "--surface": token("surface-raised"), "--line": token("line-subtle") };
}

async function libraries() {
  const [vega, lite] = await Promise.all([
    import("../../../node_modules/vega/build/vega.min.js?raw"),
    import("../../../node_modules/vega-lite/build/vega-lite.min.js?raw"),
  ]);
  return [vega.default, lite.default];
}

// No guest messages on the global window bus. A new document receives
// a single private port, and only the parent can choose its input sources.
export function LiveApp(props: Props) {
  const current = useRef(props);
  const sent = useRef<Input | null>(null);
  const port = useRef<MessagePort | null>(null);
  const [status, setStatus] = useState("正在启动…");
  const [measured, setMeasured] = useState(280);
  const [feedback, setFeedback] = useState("");
  const [attempt, restart] = useState(0);
  useLayoutEffect(() => {
    current.current = props;
    const previous = sent.current;
    if (!port.current || !previous) return;
    const next = props.input;
    // A slider event should not copy a complete series back across the process boundary.
    const changes = Object.entries(next.data).filter(([alias, rows]) =>
      previous.data[alias] !== rows && (rows.length > 0 || previous.data[alias]?.length > 0));
    const stateChanged = next.state !== previous.state && JSON.stringify(next.state) !== JSON.stringify(previous.state);
    if (!stateChanged && !changes.length && JSON.stringify(next.sources) === JSON.stringify(previous.sources)) return;
    sent.current = next;
    port.current.postMessage({ type: "input", input: { state: next.state, sources: next.sources, data: Object.fromEntries(changes) } });
  }, [props]);
  useEffect(() => {
    const timer = setTimeout(() => setStatus(s => s === "正在启动…" ? "尚未收到应用响应" : s), 10000);
    return () => clearTimeout(timer);
  }, [attempt]);
  useEffect(() => {
    const observer = new MutationObserver(() => port.current?.postMessage({ type: "theme", tokens: theme() }));
    observer.observe(document.documentElement, {attributes:true, attributeFilter:["data-theme", "class"]});
    return () => {
      observer.disconnect();
      port.current?.close();
      port.current = null;
      sent.current = null;
    };
  }, []);

  async function connect(frame: HTMLIFrameElement) {
    if (port.current || !frame.contentWindow) return;
    const {port1, port2} = new MessageChannel();
    port.current = port1;
    port1.onmessage = event => {
      if (port1 !== port.current) return;
      const {type, value} = event.data ?? {};
      if (type === "preview" && typeof value === "string" && value.length && value.length <= 24000) {
        current.current.preview?.finish(value);
      }
      if (type === "ready") setStatus(s => s === "正在启动…" || s === "尚未收到应用响应" ? "" : s);
      if (type === "height" && Number.isFinite(value)) setMeasured(Math.max(80, Math.min(Math.ceil(value), 850)));
      if (type === "error") setStatus(diagnostic(value));
      if (!props.preview && type === "ask" && typeof value === "string" && value.trim() && value.length <= 4000) setFeedback(value);
      if (type === "patch" && typeof value === "string" && value.length <= 65536) current.current.patch(value);
      if (type === "read" && typeof value?.name === "string" &&
        (value.page === undefined || (Number.isSafeInteger(value.page) && value.page > 0))) {
        current.current.read(value.name, value.page);
      }
    };
    try {
      frame.contentWindow.postMessage(guest, "*", [port2]);
      const scripts = props.vega ? await libraries() : [];
      if (port.current !== port1) return;
      sent.current = current.current.input;
      port1.postMessage({ type:"start", body:props.body, input:sent.current, actions:props.preview?.actions,
        fit: props.inline && !props.height, tokens:theme(), libraries:scripts });
    } catch { if (port.current === port1) setStatus("应用启动失败"); }
  }
  return <div className="gui-live">
    {status && !props.preview && <div className="gui-bar" role="status">{status}
      {props.repair && status !== "正在启动…" && <Button size="sm" variant="outline"
        onClick={() => props.repair?.("请修复当前应用，保留已有功能。运行提示为「" + status + "」")}>
        将修复请求加入草稿</Button>}
      <Button size="sm" variant="ghost" onClick={() => {
        port.current?.close();
        port.current = null;
        sent.current = null;
        setStatus("正在启动…");
        setFeedback("");
        restart(n => n + 1);
      }}>重新运行</Button></div>}
    <iframe key={attempt} title={props.title} sandbox="allow-scripts" referrerPolicy="no-referrer"
      style={props.inline ? {height:props.height ?? measured, flex:"none"} : undefined}
      src={"dbfox-view://frame/" + (props.vega ? "vega" : "app")} onLoad={e => void connect(e.currentTarget)} />
    {props.ask && !status && !feedback && <div className="gui-bar">
      <Button size="sm" variant="ghost" onClick={() => port.current?.postMessage({type:"share"})}>
        预览当前选项</Button>
    </div>}
    {feedback && <div className="gui-bar"><span>{feedback}</span>
      {feedback.trimStart().startsWith("{") && <Button size="sm" variant="ghost"
        onClick={() => { props.patch(feedback); setFeedback(""); }}>应用这些参数</Button>}
      {props.ask && <Button size="sm" variant="outline" onClick={() => { props.ask?.(feedback); setFeedback(""); }}>加入对话草稿</Button>}
      <Button size="sm" variant="ghost" onClick={() => setFeedback("")}>关闭</Button>
    </div>}
  </div>;
}
