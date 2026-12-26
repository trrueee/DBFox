import { useId, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { create } from "zustand";
import { Button, Popover, PopoverContent, PopoverTrigger } from "../../components/ui";
import { ErrorBoundary } from "../../components/ErrorBoundary";
import { LiveApp, type SourceInfo } from "./LiveApp";
import { useConversationStore } from "../../stores/conversationStore";
import { selectActiveConversationId, selectActiveWorkbench, useWorkspaceStore } from "../../stores/workspaceStore";
import type { AssistantMessageItem, ConversationArtifact } from "../../types/conversation";
import type { WorkspaceDockTab } from "../../types/workspace";
import { bindCitedSnapshot, PAGE_SIZE } from "../conversation/workspace/inlineSnapshot";
import { CORE_DOCK_VIEW_TYPES } from "../dlc/coreContributionIds";
import { downloadTextFile } from "../workspace/artifacts/artifactActions";
import { CollectionBindingError, NumericBindingError, compileTemplate, header, inputKey, type Header, type State, type DataSpec, type Values } from "./template";
import { readBlock, type Block } from "./fence";
import { DataSource, type DataControl, type ReadState } from "./DataSource";
import { saveDocument } from "./workspace";
import { summarizeState, trackView } from "./workContext";
import "./interactive.css";

type Props = { block: Block; item?: AssistantMessageItem; artifacts?: ConversationArtifact[]; dock?: boolean;
  workspace?: { projectId: string; generation: string; sha256?: string; path?: string } };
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
  let hint = "";
  try {
    if (first < 0) throw Error();
    const raw = JSON.parse(block.raw.slice(0, first));
    if (raw?.computed && Object.hasOwn(raw.computed, "rows")) {
      hint = "rows 是顶层数据的保留名。请改用 computed.series 并更新引用。常量数组放入 state，动态数组使用表达式字符串或带 from 的对象。";
    }
    meta = header.parse(raw);
    if (block.app && meta.computed) throw Error();
  } catch {
    return block.streaming ? <p role="status">正在生成界面…</p> :
      <>{hint && <p role="alert">{hint}</p>}<details><summary>界面说明无效，查看源码</summary><pre>{block.raw}</pre></details></>;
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
  const chatApp = block.app && !!item && !dock && !block.streaming;
  const embedded = chatApp && meta.display === "inline";
  const [running, setRunning] = useState(!!dock || embedded);
  const controls = useRef(new Map<string, DataControl>());
  const [baseline, setBaseline] = useState<State>();
  const comparable = !block.app && !block.streaming && !Object.keys(specs).length &&
    !!meta.computed && Object.keys(values).length > 0;
  const [source, setSource] = useState(false);
  const [more, setMore] = useState(false);
  const [error, setError] = useState("");
  const prefix = useId().replace(/[^A-Za-z0-9_-]/g, "");
  const [instance, setInstance] = useState(0);
  const [pages, setPages] = useState<Record<string, ReadState | undefined>>({});
  const data: Record<string, Values[]> = {};
  const sources: Record<string, SourceInfo> = {};
  const readers = !block.streaming && Object.entries(specs).map(([alias, spec]) => {
    const result = pages[alias];
    const page = typeof result === "object" && result.query === inputKey(spec, values) ? result : undefined;
    data[alias] = page?.rows ?? [];
    const delivery = spec.query ? "complete" : spec.delivery ?? "page";
    sources[alias] = page ? { delivery, returned: page.rows.length, status: "ready", total: page.total, version: page.version ?? spec.version,
      fingerprint: page.fingerprint, observedAt: page.observedAt, page: page.n, complete: page.rows.length === page.total, offset: delivery === "page" ? (page.n - 1) * PAGE_SIZE : undefined } : { delivery, status: typeof result === "string" ? result : result ? "loading" : "unloaded" };
    return <DataSource key={alias} ref={control => {
      if (control) controls.current.set(alias, control);
      else controls.current.delete(alias);
    }} alias={alias} spec={spec} page={page} binding={bindings[alias]} state={values}
      session={item?.session_id} project={project} generation={workspace?.generation}
      publish={next => {
        // A program can keep references to rows. Discard its heap on explicit
        // withdrawal or a failed revalidation, not on routine filter changes.
        if (block.app && (next === undefined || next === "error")) setInstance(id => id + 1);
        setPages(current => ({ ...current, [alias]: next }));
      }} />;
  });
  const element = useRef<HTMLElement>(null);
  const [savedPath, setSavedPath] = useState("");
  const locator = item ? JSON.stringify([item.id, item.revision, block.offset, block.end]) : undefined;
  const describe = () => ({
    kind: block.app ? "dbfox-app" : "dbfox-ui", title: meta.title,
    file: savedPath || workspace?.path, original_file: savedPath ? workspace?.path : undefined,
    file_sha256: savedPath ? undefined : workspace?.sha256,
    ...(item ? {run_id: item.run_id, message_id: item.id, offset: block.offset, end: block.end} : {}),
    ...summarizeState(values),
    ...(baseline ? { comparison: summarizeState(baseline) } : {}),
    sources: Object.entries(specs).slice(0, 12).map(([alias, spec]) => ({
      alias: alias.slice(0, 96), file: spec.file, citation: spec.source, database: spec.query?.database,
      fields: spec.fields?.map(f => f.slice(0, 96)), bindings: spec.query?.params.slice(0, 16).map(k => k.slice(0, 96)), ...sources[alias],
    })),
  });
  const describeRef = useRef(describe);
  useLayoutEffect(() => { describeRef.current = describe; });
  useLayoutEffect(() => {
    if (!element.current || !project || block.streaming) return;
    return trackView(element.current, {session: item?.session_id, project, path: workspace?.path,
      tab: dock ? "interactive:" + locator : undefined, read: () => describeRef.current()});
  }, [project, item?.session_id, workspace?.path, block.streaming, dock, locator]);
  const [saved, setSaved] = useState("");
  const saving = useRef<AbortController | null>(null);
  useEffect(() => () => { saving.current?.abort(); }, []);
  const render = useMemo(() => {
    try { return block.app ? null : compileTemplate(body); } catch { return null; }
  }, [body, block.app]);

  function update(next: State) {
    if (JSON.stringify(values) === JSON.stringify(next)) { setError(""); return; }
    if (!header.safeParse({ ...meta, state: next }).success) { setError("参数更新无效"); return; }
    setError("");
    if (!item) { setLocal(next); return; }
    useParameters.setState(s => ({
      entries: new Map(s.entries).set(identity, { session: item.session_id, values: next }),
    }));
  }
  function ask(text: string) {
    const store = useWorkspaceStore.getState();
    const session = selectActiveConversationId(store);
    if (!session || (item && session !== item.session_id) || store.activeProjectId !== project) return;
    const draft = selectActiveWorkbench(store).draftInput;
    store.setDraftInput([draft, "关于「" + meta.title + "」：" + text].filter(Boolean).join("\n\n"));
  }
  function expand() {
    const workspace = useWorkspaceStore.getState();
    if (!item || selectActiveConversationId(workspace) !== item.session_id) return;
    const locator = JSON.stringify([item.id, item.revision, block.offset, block.end]);
    workspace.openDockTab({ viewType: CORE_DOCK_VIEW_TYPES.interactive, sessionId: item.session_id,
      viewKey: "interactive:" + locator, stateKey: locator, title: meta.title, closeable: true });
  }
  function application() {
    const json = JSON.stringify({ state: values, data: {} }).replaceAll("<", "\\u003c");
    const seed = '<script id="dbfox-input" type="application/json">' + json + "</script>";
    const document = body.replace(/^\s*<!doctype html\s*>/i, "");
    return "<!--dbfox-offline-app-->\n<!doctype html>\n" + seed + "\n" + document;
  }
  function applyParameters(message: string) {
    try {
      const patch = JSON.parse(message);
      if (!patch || Array.isArray(patch) || typeof patch !== "object"
          || !Object.keys(patch).every(k => Object.hasOwn(meta.state, k))) throw Error();
      const base = item ? useParameters.getState().entries.get(identity)?.values ?? values : values;
      update({ ...base, ...patch });
    } catch { setError("应用只能更新已声明的参数。"); }
  }
  const standalone = block.app && !meta.libraries?.length && !Object.keys(specs).length &&
    !Object.keys(meta.state).length && !meta.display && !/\bdbfox\b/.test(body);
  const activeApp = block.app && running && !block.streaming;
  const refreshable = Object.keys(sources).filter(alias =>
    sources[alias].status === "ready" && (specs[alias].file || specs[alias].query));
  function documentText() {
    const spec = JSON.stringify({ ...meta, state: values });
    return standalone ? application() : [block.app ? "```dbfox-app" : "```dbfox-ui", spec, body, "```"].join("\n");
  }
  async function saveToProject() {
    if (!project || (!item && !workspace) || saving.current) return;
    const controller = new AbortController();
    saving.current = controller;
    setSaved("正在保存…");
    try {
      const path = await saveDocument(item?.session_id, project, documentText(), standalone, controller.signal, workspace?.generation);
      setSavedPath(path);
      setSaved("已新建 " + path);
    } catch {
      setSaved("未能确认保存结果，请检查项目目录。");
    } finally { saving.current = null; }
  }
  const reference = useMemo(() => {
    if (!baseline || !render) return null;
    try {
      return render(baseline, [], () => {}, undefined, meta.computed, prefix + "-base");
    } catch { return <p role="alert">基准方案无法显示</p>; }
  }, [baseline, render, meta.computed, prefix]);
  function requestChange(text: string) {
    const file = savedPath || workspace?.path;
    ask(file ? text + "\n项目文件 " + file : text);
  }
  const primary = <>
    {comparable && !source && !baseline &&
      <Button size="sm" variant="outline" onClick={() => setBaseline(values)}>设为对比基准</Button>}
    {block.app && (workspace || dock || chatApp) && <Button size="sm" variant="outline" onClick={() => {
      setPages({});
      setSource(false);
      setRunning(!running);
    }}>{running ? "停止运行" : chatApp ? "在对话中运行" : "运行应用"}</Button>}
    {!dock && item && <Button size="sm" variant="outline" onClick={expand}>
      {block.app ? "在工作区运行" : "展开"}</Button>}
    {(!block.app || Object.keys(meta.state).length > 0) && <Button size="sm" variant="ghost" onClick={() => update(meta.state)}>重置</Button>}
  </>;
  const toggleSource = <Button size="sm" variant="ghost" aria-pressed={source} onClick={() => setSource(!source)}>
    {source ? "返回界面" : "源码"}</Button>;
  const secondary = <>
    {project && (item || workspace) && <Button size="sm" variant="ghost" onClick={saveToProject}>另存到项目</Button>}
    {(item || workspace) && <Button size="sm" variant="ghost" onClick={() => requestChange("请继续修改此界面")}>继续修改</Button>}
    <Button size="sm" variant="ghost" onClick={() => {
      if (!downloadTextFile(standalone ? "app.html" : "view.md", documentText())) setSaved("无法下载，请复制源码。");
    }}>{standalone ? "下载 HTML" : "下载参数与源码"}</Button>
  </>;
  const tools = chatApp && !embedded ? <>
    {primary}
    {source && toggleSource}
    <Popover open={more} onOpenChange={setMore}>
      <PopoverTrigger asChild><Button size="sm" variant="ghost" aria-label={meta.title + "更多操作"}>更多</Button></PopoverTrigger>
      <PopoverContent align="end" className="gui-more" aria-label="应用操作" onClick={event => {
        if (event.target instanceof Element && event.target.closest("button")) setMore(false);
      }}>{!source && toggleSource}{secondary}</PopoverContent>
    </Popover>
  </> : <>{primary}{toggleSource}{secondary}</>;
  const app = activeApp && <LiveApp key={instance} body={body} title={meta.title} inline={chatApp} height={meta.height}
    repair={item || workspace ? requestChange : undefined}
    vega={!!meta.libraries?.includes("vega")} input={{ state: values, data, sources }}
    patch={applyParameters} ask={item || workspace ? ask : undefined} read={(name, page) => controls.current.get(name)?.read(page)} />;

  let content: ReactNode;
  if (source) content = <pre>{block.raw}</pre>;
  else if (block.app) content = block.streaming ? <p role="status">正在生成应用…</p> : !activeApp &&
    <p>{embedded || dock ? "应用已停止" : "运行后将执行页面脚本。读取项目数据需要单独授权。"}</p>;
  else try {
    if (!render) throw Error();
    content = render(values, data.rows ?? [], patch => update({ ...values, ...patch }),
      item && !block.streaming ? ask : undefined, meta.computed, prefix, data, () => setError("参数更新无效"));
  } catch (cause) {
    content = block.streaming ? <p>正在生成界面…</p> : <p role="alert">{cause instanceof CollectionBindingError
      ? 'data-each 需要数组。顶层查询结果用 data-each="rows"，命名数据源用对应别名。'
      : cause instanceof NumericBindingError
        ? "format 或 fixed 未得到有限数值，请检查字段、变量名和除数。"
        : "界面表达式或结构无效，可查看源码或重置参数。"}</p>;
  }
  const pane = (!activeApp || source) && <div className="gui-body" inert={block.streaming} aria-busy={block.streaming}>
    {baseline && !source && <strong>当前方案</strong>}
    <ErrorBoundary key={source ? "source" : "view"} fallback={<p role="alert">界面渲染失败，请查看源码。</p>}>
      {content}
    </ErrorBoundary>
  </div>;
  const inline = embedded || (!dock && !block.app && meta.display !== "panel");
  const layout = dock ? "gui gui-dock" : inline ? "gui gui-inline" : "gui";
  return <section ref={element} className={layout + (activeApp && !chatApp ? dock ? " gui-app" : " gui-app gui-file-app" : "")} aria-label={meta.title}>
    {inline ? !block.streaming && <details className="gui-actions">
      <summary aria-label={meta.title + "操作"}>•••</summary><div onClick={event => {
        if (event.target instanceof Element && event.target.closest("button")) {
          event.currentTarget.closest("details")?.removeAttribute("open");
        }
      }}>{tools}</div>
    </details> : <header className="gui-bar"><strong>{meta.title}</strong>
      {block.streaming ? <small role="status">生成中…</small> : tools}</header>}
    {saved && <div className="gui-bar" role="status">{saved}</div>}
    {activeApp && Object.keys(specs).length > 0 && <small>读取后会向应用脚本提供所选数据。清除会停止刷新，停止应用可释放页面。</small>}
    {(!block.app || activeApp) && readers}
    {(!block.app || activeApp) && refreshable.length > 1 && <div className="gui-bar">
      <Button size="sm" variant="outline" onClick={() => {
        for (const alias of refreshable) controls.current.get(alias)?.read();
      }}>刷新已载入的来源（{refreshable.length}）</Button>
      <span>各来源独立读取，时间可能不同。</span>
    </div>}
    {error && <p role="alert">{error}</p>}
    {activeApp && <div className="gui-live-host" hidden={source}>{app}</div>}
    {baseline && !source && <div className="gui-bar">
      <strong>方案对比</strong>
      <Button size="sm" variant="ghost" onClick={() => update(baseline)}>恢复基准值</Button>
      {(item || workspace) && <Button size="sm" variant="ghost" onClick={() =>
        ask("请复核两个方案的口径、单位和计算依据，说明差异对决策的影响。\n基准参数 " +
          JSON.stringify(summarizeState(baseline)) + "\n当前参数 " + JSON.stringify(summarizeState(values)))
      }>请 AI 复核方案</Button>}
      <Button size="sm" variant="ghost" onClick={() => setBaseline(undefined)}>结束对比</Button>
    </div>}
    {baseline && !source ? <div className="gui-compare">
      <section aria-label="基准方案">
        <strong>基准方案 · 只读</strong>
        <fieldset disabled className="gui-body">
          <ErrorBoundary fallback={<p role="alert">基准方案无法显示</p>}>{reference}</ErrorBoundary>
        </fieldset>
      </section>
      {pane}
    </div> : pane}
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
