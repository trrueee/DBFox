import { useId, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { create } from "zustand";
import { Button } from "../../components/ui";
import { ErrorBoundary } from "../../components/ErrorBoundary";
import { HtmlPreview } from "../../components/resources/HtmlPreview";
import { useConversationStore } from "../../stores/conversationStore";
import { selectActiveConversationId, selectActiveWorkbench, useWorkspaceStore } from "../../stores/workspaceStore";
import type { AssistantMessageItem, ConversationArtifact } from "../../types/conversation";
import type { WorkspaceDockTab } from "../../types/workspace";
import { bindCitedSnapshot } from "../conversation/workspace/inlineSnapshot";
import { CORE_DOCK_VIEW_TYPES } from "../dlc/coreContributionIds";
import { downloadTextFile } from "../workspace/artifacts/artifactActions";
import { compileTemplate, header, parameters, type Header, type State, type DataSpec, type Values } from "./template";
import { readBlock, type Block } from "./fence";
import { DataSource, type Page } from "./DataSource";
import { saveDocument } from "./workspace";
import "./interactive.css";

type Props = { block: Block; item?: AssistantMessageItem; artifacts?: ConversationArtifact[]; dock?: boolean;
  workspace?: { projectId: string; generation: string } };
type Controls = { session: string; values: State };
// Share parameters across chat and Dock, never cache rows or write inputs to browser storage.
const useParameters = create(() => ({ entries: new Map<string, Controls>() }));
useConversationStore.subscribe((state, previous) => {
  if (state.detailById === previous.detailById) return;
  const entries = new Map(useParameters.getState().entries);
  for (const [key, { session }] of entries) {
    const a = previous.detailById[session], b = state.detailById[session];
    if (!b || a?.project_id !== b.project_id || a?.context_epoch !== b.context_epoch ||
      JSON.stringify(a?.resource_intents) !== JSON.stringify(b.resource_intents)) entries.delete(key);
  }
  if (entries.size !== useParameters.getState().entries.size) useParameters.setState({ entries });
});

export function InteractiveDocument(props: Props) {
  const { block, item, artifacts } = props;
  const detail = useConversationStore(s => item ? s.detailById[item.session_id] : undefined);
  const first = block.raw.indexOf("\n");
  let meta: Header;
  try {
    if (first < 0) throw Error();
    meta = header.parse(JSON.parse(block.raw.slice(0, first)));
    if (block.app && meta.computed) throw Error();
  } catch {
    return block.streaming ? <p role="status">正在生成界面…</p> :
      <details><summary>界面说明无效，查看源码</summary><pre>{block.raw}</pre></details>;
  }
  const specs: Record<string, DataSpec> = { ...(meta.fields ? { rows: meta } : {}), ...meta.sources };
  const bindings = Object.fromEntries(Object.entries(specs).map(([alias, b]) => [alias,
    !block.streaming && b.source && b.version && item && artifacts && detail
      ? bindCitedSnapshot(b.source, b.version, item, artifacts) : null]));
  const identity = JSON.stringify([item?.session_id, item?.id, item?.revision, block.offset,
    detail?.project_id, detail?.context_epoch, detail?.resource_intents, Object.values(bindings).map(b => b?.key), block.raw.slice(0, first), props.workspace]);
  return <DocumentBody key={block.streaming ? "preview" : identity} {...props} identity={identity}
    meta={meta} body={block.raw.slice(first + 1)} bindings={bindings} specs={specs} project={detail?.project_id ?? props.workspace?.projectId} />;
}

function DocumentBody({ block, item, dock, identity, meta, body, specs, bindings, project, workspace }: Props & {
  identity: string; meta: Header; body: string; specs: Record<string, DataSpec>;
  bindings: Record<string, ReturnType<typeof bindCitedSnapshot>>; project?: string | null;
}) {
  const [local, setLocal] = useState<State>(meta.state);
  const shared = useParameters(s => s.entries.get(identity)?.values);
  const values = item ? shared ?? meta.state : local;
  const [running, setRunning] = useState(false);
  const [source, setSource] = useState(false);
  const [error, setError] = useState("");
  const prefix = useId().replace(/[^A-Za-z0-9_-]/g, "");
  const [pages, setPages] = useState<Record<string, Page | undefined>>({});
  const data: Record<string, Values[]> = {};
  const readers = !block.streaming && Object.entries(specs).map(([alias, spec]) => {
    const page = pages[alias]?.query === JSON.stringify(parameters(spec, values)) ? pages[alias] : undefined;
    data[alias] = page?.rows ?? [];
    return <DataSource key={alias} alias={alias} spec={spec} page={page} binding={bindings[alias]} state={values}
      session={item?.session_id} project={project} generation={workspace?.generation}
      publish={next => setPages(current => ({ ...current, [alias]: next }))} />;
  });
  const [saved, setSaved] = useState("");
  const saving = useRef<AbortController | null>(null);
  useEffect(() => () => { saving.current?.abort(); }, []);
  const render = useMemo(() => {
    try { return block.app ? null : compileTemplate(body); } catch { return null; }
  }, [body, block.app]);

  function update(next: State) {
    if (!header.safeParse({ ...meta, state: next }).success) { setError("参数更新无效"); return; }
    setError("");
    if (!item) { setLocal(next); return; }
    useParameters.setState(s => ({
      entries: new Map(s.entries).set(identity, { session: item.session_id, values: next }),
    }));
  }
  function ask(text: string) {
    const workspace = useWorkspaceStore.getState();
    if (!item || selectActiveConversationId(workspace) !== item.session_id) return;
    const draft = selectActiveWorkbench(workspace).draftInput;
    workspace.setDraftInput([draft, "关于「" + meta.title + "」：" + text].filter(Boolean).join("\n\n"));
  }
  function expand() {
    const workspace = useWorkspaceStore.getState();
    if (!item || selectActiveConversationId(workspace) !== item.session_id) return;
    const locator = JSON.stringify([item.id, item.revision, block.offset, block.end]);
    workspace.openDockTab({ viewType: CORE_DOCK_VIEW_TYPES.interactive, sessionId: item.session_id,
      viewKey: "interactive:" + locator, stateKey: locator, title: meta.title, closeable: true });
  }
  function application(input: object) {
    const json = JSON.stringify({ state: values, data: input }).replaceAll("<", "\\u003c");
    const seed = '<script id="dbfox-input" type="application/json">' + json + "</script>";
    const document = body.replace(/^\s*<!doctype html\s*>/i, "");
    return "<!--dbfox-offline-app-->\n<!doctype html>\n" + seed + "\n" + document;
  }
  function applyParameters(message: string) {
    try {
      const patch = JSON.parse(message);
      if (!patch || Array.isArray(patch) || typeof patch !== "object"
          || !Object.keys(patch).every(k => Object.hasOwn(meta.state, k))) throw Error();
      update({ ...values, ...patch });
    } catch { setError("应用只能更新已声明的参数。"); }
  }
  const standalone = block.app && !Object.keys(specs).length;
  function documentText() {
    const spec = JSON.stringify({ ...meta, state: values });
    return standalone ? application({}) : [block.app ? "```dbfox-app" : "```dbfox-ui", spec, body, "```"].join("\n");
  }
  async function saveToProject() {
    if (!project || !item || saving.current) return;
    const controller = new AbortController();
    saving.current = controller;
    setSaved("正在保存…");
    try {
      const path = await saveDocument(item.session_id, project, documentText(), standalone, controller.signal);
      setSaved("已新建 " + path);
    } catch {
      setSaved("未能确认保存结果，请检查项目目录。");
    } finally { saving.current = null; }
  }
  const tools = <>
    {!dock && item && <Button size="sm" variant="outline" onClick={expand}>
      {block.app ? "在工作区运行" : "展开"}</Button>}
    {block.app && workspace && <Button size="sm" variant="outline" onClick={() => { setPages({}); setRunning(!running); }}>{running ? "停止运行" : "运行应用"}</Button>}
    {(!block.app || Object.keys(meta.state).length > 0) && <Button size="sm" variant="ghost" onClick={() => update(meta.state)}>重置</Button>}
    <Button size="sm" variant="ghost" aria-pressed={source} onClick={() => setSource(!source)}>
      {source ? "返回界面" : "源码"}</Button>
    {project && item && <Button size="sm" variant="ghost" onClick={saveToProject}>另存到项目</Button>}
    {item && <Button size="sm" variant="ghost" onClick={() => ask("请继续修改此界面（消息 " + item.id +
      "，位置 " + block.offset + "），当前参数 " + JSON.stringify(values))}>继续修改</Button>}
    {saved && <span role="status">{saved}</span>}
    <Button size="sm" variant="ghost" onClick={() => {
      if (!downloadTextFile(standalone ? "app.html" : "view.md", documentText())) setSaved("无法下载，请复制源码。");
    }}>{standalone ? "下载 HTML" : "下载参数与源码"}</Button>
  </>;
  if ((dock || running) && block.app) return <section className={dock ? "gui-app" : "gui-app gui-file-app"}>
    <div className="gui-bar"><strong>{meta.title}</strong>{tools}</div>
    {Object.keys(specs).length > 0 && <small>读取后会将所选字段的当前页提供给应用脚本，并重新运行应用。</small>}
    {readers}
    {error && <p role="alert">{error}</p>}
    {source ? <pre>{block.raw}</pre> : <HtmlPreview name={meta.title} content={application(data)}
      onParameters={Object.keys(meta.state).length ? applyParameters : undefined}
      onAsk={item ? msg => ask(msg || "请继续修改应用") : undefined} />}
  </section>;

  let content: ReactNode;
  if (source) content = <pre>{block.raw}</pre>;
  else if (block.app) content = <p>独立网页应用 · 运行后可执行页面脚本，只能读取你在工作区提供的数据页。</p>;
  else try {
    if (!render) throw Error();
    content = render(values, data.rows ?? [], patch => update({ ...values, ...patch }),
      item && !block.streaming ? ask : undefined, meta.computed, prefix, data, () => setError("参数更新无效"));
  } catch {
    content = block.streaming ? <p>正在生成界面…</p> : <p role="alert">界面表达式或结构无效，可查看源码或重置参数。</p>;
  }
  const inline = !dock && !block.app && meta.display !== "panel";
  return <section className={dock ? "gui gui-dock" : inline ? "gui gui-inline" : "gui"} aria-label={meta.title}>
    {inline ? !block.streaming && <details className="gui-actions">
      <summary aria-label={meta.title + "操作"}>•••</summary><div>{tools}</div>
    </details> : <header className="gui-bar"><strong>{meta.title}</strong>
      {block.streaming ? <small role="status">生成中…</small> : tools}</header>}
    {!block.app && readers}
    {error && <p role="alert">{error}</p>}
    <div className="gui-body" inert={block.streaming} aria-busy={block.streaming}>
      <ErrorBoundary key={source ? "source" : "view"} fallback={<p role="alert">界面渲染失败，请查看源码。</p>}>
        {content}
      </ErrorBoundary>
    </div>
  </section>;
}

export function InteractiveDock({ tab }: { tab: WorkspaceDockTab }) {
  const detail = useConversationStore(s => s.detailById[tab.sessionId ?? ""]);
  const artifacts = useConversationStore(s => s.artifactsById);
  const lost = <p role="status">原回答暂不可用，请在对话中重新展开。</p>;
  if (!detail || !tab.stateKey) return lost;
  let selected: Props;
  try {
    const [id, revision, offset, end] = JSON.parse(tab.stateKey);
    const item = detail.items.find(i => i.id === id && i.revision === revision);
    if (!item || item.type !== "message" || item.payload.role !== "assistant" || item.payload.phase === "commentary"
      || item.session_id !== detail.id || item.status !== "completed" || item.payload.completion_disposition !== "complete"
      || !detail.runs.some(r => r.id === item.run_id && r.status === "completed" && !r.cancel_requested)) return lost;
    const text = item.payload.content;
    if (!Number.isSafeInteger(offset) || !Number.isSafeInteger(end) || offset < 0 || end > text.length) return lost;
    const block = readBlock(text, offset, end, false);
    if (!block) return lost;
    selected = { dock: true, item: item as AssistantMessageItem, artifacts: Object.values(artifacts), block };
  } catch { return lost; }
  return <InteractiveDocument {...selected} />;
}
