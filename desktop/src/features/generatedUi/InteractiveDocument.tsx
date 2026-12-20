import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { create } from "zustand";
import { Button } from "../../components/ui";
import { ErrorBoundary } from "../../components/ErrorBoundary";
import { HtmlPreview } from "../../components/resources/HtmlPreview";
import { useConversationStore } from "../../stores/conversationStore";
import { selectActiveConversationId, selectActiveWorkbench, useWorkspaceStore } from "../../stores/workspaceStore";
import type { AssistantMessageItem, ConversationArtifact } from "../../types/conversation";
import type { WorkspaceDockTab } from "../../types/workspace";
import { bindCitedSnapshot, PAGE_SIZE, readSnapshotPage, type ArtifactSnapshotBinding } from "../conversation/workspace/inlineSnapshot";
import { CORE_DOCK_VIEW_TYPES } from "../dlc/coreContributionIds";
import { downloadTextFile } from "../workspace/artifacts/artifactActions";
import { compileTemplate, header, type Header, type Values } from "./template";
import { readBlock, type Block } from "./fence";
import { readWorkspaceRows, saveDocument } from "./workspace";
import "./interactive.css";

type Props = { block: Block; item?: AssistantMessageItem; artifacts?: ConversationArtifact[]; dock?: boolean;
  workspace?: { projectId: string; generation: string } };
type Controls = { session: string; values: Values };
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
    if (block.app && (meta.fields || meta.computed || Object.keys(meta.state).length)) throw Error();
  } catch {
    return block.streaming ? <p role="status">正在生成界面…</p> :
      <details><summary>界面说明无效，查看源码</summary><pre>{block.raw}</pre></details>;
  }
  const binding = !block.streaming && meta.source && meta.version && item && artifacts && detail
    ? bindCitedSnapshot(meta.source, meta.version, item, artifacts) : null;
  const identity = JSON.stringify([item?.session_id, item?.id, item?.revision, block.offset,
    detail?.project_id, detail?.context_epoch, detail?.resource_intents, binding?.key, props.workspace]);
  return <DocumentBody key={block.streaming ? "preview" : identity} {...props} identity={identity}
    meta={meta} body={block.raw.slice(first + 1)} binding={binding} project={detail?.project_id ?? props.workspace?.projectId} />;
}

function DocumentBody({ block, item, dock, identity, meta, body, binding, project, workspace }: Props & {
  identity: string; meta: Header; body: string; binding: ArtifactSnapshotBinding | null; project?: string | null;
}) {
  const [local, setLocal] = useState<Values>(meta.state);
  const shared = useParameters(s => s.entries.get(identity)?.values);
  const values = item ? shared ?? meta.state : local;
  const [source, setSource] = useState(false);
  const [error, setError] = useState("");
  const filters = meta.filters?.map(({ field, operator, bind }) => ({ field, operator, value: values[bind] }));
  const query = JSON.stringify(filters);
  const [loaded, setPage] = useState<{ n: number; rows: Values[]; total: number; query: string }>();
  const page = loaded?.query === query ? loaded : undefined;
  const [loading, setLoading] = useState(false);
  const [file, setFile] = useState<{ rows: Values[]; sha: string }>();
  const [saved, setSaved] = useState("");
  const saving = useRef<AbortController | null>(null);
  const pending = useRef<AbortController | null>(null);
  useEffect(() => () => { pending.current?.abort(); saving.current?.abort(); }, []);
  const render = useMemo(() => {
    try { return block.app ? null : compileTemplate(body); } catch { return null; }
  }, [body, block.app]);

  function update(next: Values) {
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
  async function load(n: number) {
    if (!meta.fields) return;
    pending.current?.abort();
    const controller = new AbortController();
    pending.current = controller;
    setPage(undefined); setLoading(true); setError("");
    try {
      let rows: Values[], total: number;
      if (meta.file && (item || workspace) && project) {
        if (!n) setFile(undefined);
        const data = n && file ? file : await readWorkspaceRows(item?.session_id, project, meta.file,
          meta.fields, controller.signal, workspace?.generation);
        controller.signal.throwIfAborted();
        setFile(data);
        n ||= 1;
        rows = data.rows.slice((n - 1) * PAGE_SIZE, n * PAGE_SIZE);
        total = data.rows.length;
      } else if (binding) ({ rows, total } = await readSnapshotPage(binding, meta.fields, controller.signal, n, filters, meta.sort));
      else throw Error();
      if (!controller.signal.aborted) setPage({ n, rows, total, query });
    } catch {
      if (!controller.signal.aborted) setError("无法核对数据版本、字段类型或读取权限。");
    } finally {
      if (pending.current === controller) { pending.current = null; setLoading(false); }
    }
  }
  const application = "<!--dbfox-offline-app-->\n" + body;
  function documentText() {
    const spec = JSON.stringify({ ...meta, state: values });
    return block.app ? application : ["```dbfox-ui", spec, body, "```"].join("\n");
  }
  async function saveToProject() {
    if (!project || !item || saving.current) return;
    const controller = new AbortController();
    saving.current = controller;
    setSaved("正在保存…");
    try {
      const path = await saveDocument(item.session_id, project, documentText(), block.app, controller.signal);
      setSaved("已新建 " + path);
    } catch {
      setSaved("未能确认保存结果，请检查项目目录。");
    } finally { saving.current = null; }
  }
  const tools = <>
    {!dock && item && <Button size="sm" variant="outline" onClick={expand}>
      {block.app ? "在工作区运行" : "展开"}</Button>}
    {!block.app && <Button size="sm" variant="ghost" onClick={() => update(meta.state)}>重置</Button>}
    <Button size="sm" variant="ghost" aria-pressed={source} onClick={() => setSource(!source)}>
      {source ? "返回界面" : "源码"}</Button>
    {project && item && <Button size="sm" variant="ghost" onClick={saveToProject}>另存到项目</Button>}
    {saved && <span role="status">{saved}</span>}
    <Button size="sm" variant="ghost" onClick={() => {
      if (!downloadTextFile(block.app ? "app.html" : "view.md", documentText())) setSaved("无法下载，请复制源码。");
    }}>{block.app ? "下载 HTML" : "下载参数与源码"}</Button>
  </>;
  if (dock && block.app && !source) return <HtmlPreview name={meta.title} content={application} onAsk={msg => ask(msg || "请继续修改应用")} controls={tools} />;

  let content: ReactNode;
  if (source) content = <pre>{block.raw}</pre>;
  else if (block.app) content = <p>独立网页应用 · 运行后可执行页面脚本，不接入数据库。</p>;
  else try {
    if (!render) throw Error();
    content = render(values, page?.rows ?? [], (key, value) => update({ ...values, [key]: value }),
      item && !block.streaming ? ask : undefined, meta.computed);
  } catch {
    content = block.streaming ? <p>正在生成界面…</p> : <p role="alert">界面表达式或结构无效，可查看源码或重置参数。</p>;
  }
  return <section className={dock ? "gui gui-dock" : "gui"} aria-label={meta.title}>
    <header className="gui-bar"><strong>{meta.title}</strong>
      {block.streaming ? <small role="status">生成中…</small> : tools}</header>
    {meta.fields && !block.streaming && <div className="gui-bar">
      {!binding && !(meta.file && (item || workspace) && project) ? <span role="status">当前上下文没有可用的数据授权，未读取数据。</span> : <>
        <span>{binding ? "快照 v" + binding.version + " · " + binding.rowCount + " 行" :
          "项目文件 " + meta.file + (file ? " · " + file.rows.length + " 行 · " + file.sha.slice(0, 10) : "")}
          {" · "}{page ? (page.total === 0 ? "没有匹配行" : "匹配 " + page.total + " 行 · 第 " + page.n + " 页，仅计算本页")
            : loading ? "读取中…" : loaded ? "筛选已修改，请重新读取" : "未载入"}</span>
        {loading ? <Button size="sm" variant="ghost" onClick={() => pending.current?.abort()}>取消读取</Button> :
          <Button size="sm" variant="outline" onClick={() => load(meta.file ? 0 : page?.n ?? 1)}>{page ? "重新读取" : "读取数据"}</Button>}
        {page && <>
          <Button size="sm" variant="ghost" disabled={page.n === 1} onClick={() => load(page.n - 1)}>上一页</Button>
          <Button size="sm" variant="ghost" disabled={page.n * PAGE_SIZE >= page.total} onClick={() => load(page.n + 1)}>下一页</Button>
          <Button size="sm" variant="ghost" onClick={() => { setPage(undefined); setFile(undefined); }}>清除数据</Button>
        </>}
      </>}
    </div>}
    {error && <p role="alert">{error}</p>}
    <div className="gui-body" inert={block.streaming} aria-busy={block.streaming || loading}>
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
