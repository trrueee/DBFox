import { useLayoutEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { GitBranchIcon, PlayIcon } from "@/components/icons";
import {
  selectActiveWorkbenchReferences,
  selectActiveConversationId,
  selectActiveWorkbench,
  useWorkspaceStore,
} from "../../stores/workspaceStore";
import { ensureDraft } from "../conversation/ensureDraft";
import { invokeBoundDlcOperation } from "../dlc/extensionHost";
import {
  blank,
  comparisonNotes,
  dataApi,
  definition,
  filesApi,
  idPattern,
  kinds,
  labels,
  layout,
  parameters,
  readFlow,
  type Flow,
  type Ref,
  type Report,
  type Source,
  type Step,
} from "./flow";
import { Canvas, Editor } from "./Canvas";
import { Catalog, Keys, Output } from "./Inspect";
import { Inputs, DatasetColumns } from "./Transform";
import { FileSource } from "./FileSource";
import "./prep.css";

type Binding = { binding: { binding_generation: string } | null };
type Tab = "配置" | "结果" | "参数" | "记录";
const tabs: Tab[] = ["配置", "结果", "参数", "记录"];
function message(e: unknown) {
  return e instanceof Error ? e.message : "操作失败，请检查项目授权。";
}

export default function EngineeringDock({ projectId }: { projectId: string }) {
  const session = useWorkspaceStore(
    (s) => selectActiveConversationId(s) ?? selectActiveWorkbench(s).draftConversationId,
  );
  const [error, setError] = useState("");
  const [opening, setOpening] = useState(false);
  if (!session)
    return (
      <section className="prep prep-start">
        <GitBranchIcon size={30} />
        <h3>数据准备</h3>
        <p>在当前项目中创建分析会话，用于保存查询快照、检查结果和运行记录。</p>
        <button
          className="prep-primary"
          disabled={opening}
          onClick={async () => {
            setOpening(true);
            try {
              await ensureDraft("数据准备");
            } catch (e) {
              setError(message(e));
            } finally {
              setOpening(false);
            }
          }}
        >
          开始准备数据
        </button>
        {error && <p role="alert">{error}</p>}
      </section>
    );
  return <Workbench key={session} projectId={projectId} session={session} />;
}

// Drafts belong to the open Dock tab. Never put code or observations in localStorage.
type Draft = {
  model: Flow;
  params: string;
  stamp?: { sha: string; generation: string; content: string };
  active: string;
  tab: Tab;
  report?: Report;
  ran: string;
};
const drafts = new Map<string, Draft>();
useWorkspaceStore.subscribe((state) => {
  if (!drafts.size) return;
  const open = new Set(Object.values(state.workbenchByConversation).flatMap((w) => w.tabs.map((t) => t.viewKey)));
  for (const key of drafts.keys()) if (!open.has(key)) drafts.delete(key);
});

function Workbench({ projectId, session }: { projectId: string; session: string }) {
  const api = dataApi(projectId, session);
  const viewKey = useWorkspaceStore((state) => "flow:" + selectActiveWorkbench(state).scopeId);
  const draft = drafts.get(viewKey);
  const [model, setModel] = useState(() => draft?.model ?? blank());
  const [params, setParams] = useState(draft?.params ?? "{}");
  const [stamp, setStamp] = useState<Draft["stamp"]>(draft?.stamp);
  const [active, setActive] = useState(draft?.active ?? "");
  const [tab, setTab] = useState<Tab>(draft?.tab ?? "配置");
  const [epoch, setEpoch] = useState(0);
  const [busy, setBusy] = useState("");
  const [notice, setNotice] = useState("");
  const [report, setReport] = useState<Report | undefined>(draft?.report);
  const [ran, setRan] = useState(draft?.ran ?? "");
  const [search, setSearch] = useState("");
  const [review, setReview] = useState<{ nodes: Step[]; target?: string }>();
  const [controller, setController] = useState<AbortController>();
  const [expand, setExpand] = useState(false);
  const [follow, setFollow] = useState(!draft?.report || draft.report.actor === "pi");
  const [alias, setAlias] = useState("");
  const [reuse, setReuse] = useState(false);
  const [kind, setKind] = useState<Step["kind"]>("source");
  useLayoutEffect(() => {
    if (viewKey) drafts.set(viewKey, { model, params, stamp, active, tab, report, ran });
  }, [viewKey, model, params, stamp, active, tab, report, ran]);
  const binding = useQuery({
    queryKey: ["prep-binding", projectId],
    retry: false,
    queryFn: ({ signal }) =>
      invokeBoundDlcOperation<Binding>("dbfox.workspace", "binding.get", {}, { projectId, signal }),
  });
  const generation = binding.data?.binding?.binding_generation;
  const files = filesApi(projectId, generation ?? "");
  const list = useQuery({
    queryKey: ["prep-files", projectId, generation],
    refetchInterval: 8000,
    enabled: !!generation,
    retry: false,
    queryFn: ({ signal }) =>
      files<{ entries: { name: string; is_dir: boolean }[]; truncated: boolean }>("list", { path: "" }, signal),
  });
  const sources = useQuery({
    queryKey: ["prep-data", projectId, session, search],
    retry: false,
    queryFn: ({ signal }) =>
      api<{ datasets: Source[]; capture_sources: Source[]; next_offset?: number }>(
        "datasets.list",
        { search },
        signal,
      ),
  });
  const history = useQuery({
    queryKey: ["prep-history", projectId, session, model.flow],
    enabled: tab === "记录",
    retry: false,
    queryFn: ({ signal }) => api<{ runs: Report[] }>("flows.history", { flow: model.flow }, signal),
  });
  const activity = useQuery({
    queryKey: ["prep-activity", projectId, session],
    retry: false,
    queryFn: ({ signal }) => api<{ runs: Report[] }>("flows.activity", {}, signal),
    refetchInterval: controller ? 750 : 2500,
  });
  const latest = activity.data?.runs[0];
  const node = model.nodes.find((n) => n.id === active);
  const comparison = report ? comparisonNotes(report) : [];
  const result = report?.results.find((r) => r.id === active);
  const parents = node?.inputs.map((key) => report?.results.find((r) => r.id === key)?.output) ?? [];
  const path = model.flow + ".flow.json";
  const text = JSON.stringify({ ...model, params }, null, 2);
  const dirty = stamp ? stamp.content !== text : model.nodes.length > 0;
  const stale = report && ran !== text;
  const watching =
    !!latest?.file_sha &&
    latest.actor === "pi" &&
    !!generation &&
    follow &&
    !dirty &&
    !busy &&
    !review &&
    (!model.nodes.length || model.flow === latest.flow);
  const shared = useQuery({
    queryKey: ["prep-shared", projectId, session, generation, latest?.file_sha],
    enabled: watching,
    retry: false,
    gcTime: 0,
    queryFn: () => readFlow(files, latest!.flow + ".flow.json"),
  });
  // React can apply a new external revision before committing the render. Never
  // replace an edited draft, an open review or a deliberately selected history item.
  if (
    watching &&
    shared.data &&
    latest &&
    generation &&
    shared.data.sha === latest.file_sha &&
    (report?.id !== latest.id ||
      report.results.length !== latest.results.length ||
      report.running !== latest.running ||
      report.cancelled !== latest.cancelled)
  ) {
    const file = shared.data;
    const next = file.model;
    const paramText = JSON.stringify(next.params, null, 2);
    const content = JSON.stringify({ ...next, params: paramText }, null, 2);
    if (stamp?.sha !== file.sha) {
      setModel(next);
      setParams(paramText);
      setStamp({ sha: file.sha, generation, content });
      setActive(next.nodes.find((n) => n.id === latest.target)?.id ?? next.nodes[0]?.id ?? "");
      setEpoch((v) => v + 1);
    }
    setReport(latest);
    setRan(content);
    setReuse(false);
    if (!latest.running) {
      const issue = latest.results.find((r) => ["failed", "review"].includes(r.status));
      setActive(issue?.id ?? latest.target ?? latest.results.at(-1)?.id ?? "");
      setTab("结果");
    }
  }
  const running = controller && latest?.actor === "user" && latest.flow === model.flow ? latest : report;
  const sourceList = node?.kind === "source" ? sources.data?.capture_sources : sources.data?.datasets;
  const parse = () => {
    const p = parameters.safeParse(JSON.parse(params));
    if (!p.success) throw Error("参数值必须是数字、文本、布尔值或 null。");
    const checked = definition.safeParse({ ...model, params: p.data });
    if (!checked.success) throw Error("请检查流程名称、节点 ID、程序长度与参数。");
    return checked.data;
  };
  function select(id: string) {
    setActive(id);
    setTab("配置");
    setNotice("");
  }
  function replaceNodes(nodes: Step[]) {
    setModel({ ...model, nodes });
  }
  function patch(id: string, change: Partial<Step>) {
    replaceNodes(model.nodes.map((n) => (n.id === id ? { ...n, ...change } : n)));
  }
  function connect(source: string, target: string) {
    const next = model.nodes.find((n) => n.id === target);
    if (!next || next.inputs.includes(source)) return;
    const seen = new Set([source]);
    for (const key of seen) model.nodes.find((n) => n.id === key)?.inputs.forEach((p) => seen.add(p));
    if (seen.has(target) || next.inputs.length >= 4) {
      setNotice("不能形成环路，每个计算节点最多连接 4 个输入。");
      return;
    }
    patch(target, { inputs: [...next.inputs, source] });
    select(target);
  }
  function add() {
    let index = model.nodes.length + 1;
    while (model.nodes.some((n) => n.id === kind + index)) index++;
    const id = alias.trim() || kind + index;
    if (!idPattern.test(id) || id === "data" || model.nodes.some((n) => n.id === id)) {
      setNotice("请使用唯一的小写英文 ID，以字母开头，可含数字和下划线，最多 32 位，保留名 data 除外。");
      return;
    }
    const inputs = node && kind !== "source" && kind !== "dataset" ? [node.id] : [];
    const created = [
      ...model.nodes,
      { id, kind, inputs, x: 0, y: 0, code: "", grain: "", keys: [], database_id: "", resource_version: "" },
    ];
    replaceNodes(layout(created));
    setEpoch(epoch + 1);
    select(id);
    setAlias("");
    setNotice("");
  }
  async function action(label: string, fn: () => Promise<void>) {
    if (busy) return;
    setBusy(label);
    setNotice("");
    try {
      await fn();
    } catch (e) {
      setNotice(e instanceof SyntaxError ? "JSON 格式错误，请检查参数和文件。" : message(e));
    } finally {
      setBusy("");
    }
  }
  function open(name: string) {
    if (dirty && !window.confirm("放弃尚未保存的修改？")) return;
    void action("正在打开", async () => {
      const loaded = name ? await readFlow(files, name) : undefined;
      const next = loaded?.model ?? blank(),
        paramText = JSON.stringify(next.params, null, 2);
      setFollow(!!loaded);
      setModel(next);
      setParams(paramText);
      setStamp(
        loaded
          ? {
              sha: loaded.sha,
              generation: generation!,
              content: JSON.stringify({ ...next, params: paramText }, null, 2),
            }
          : undefined,
      );
      setReport(undefined);
      setRan("");
      setReuse(false);
      select(next.nodes[0]?.id ?? "");
      setEpoch(epoch + 1);
    });
  }
  function save() {
    void action("正在保存", async () => {
      if (!generation || (stamp && stamp.generation !== generation))
        throw Error("项目目录发生变化，请重新打开流程。");
      const written = await files<{ sha256: string }>("write", {
        path,
        content: JSON.stringify(parse(), null, 2),
        expected_sha256: stamp?.sha,
      });
      setStamp({ sha: written.sha256, generation, content: text });
      setNotice("已保存到 " + path);
      void list.refetch();
    });
  }
  function run(target?: string, approved?: Step[]) {
    const needed = new Set(target ? [target] : model.nodes.map((n) => n.id));
    for (const id of needed) model.nodes.find((n) => n.id === id)?.inputs.forEach((k) => needed.add(k));
    const programs = model.nodes.filter((n) => needed.has(n.id) && n.kind === "python" && !n.database_id);
    if (programs.length && !approved) {
      setReview({ nodes: programs, target });
      return;
    }
    setReview(undefined);
    void action("正在执行并保存快照", async () => {
      if (stamp && (!generation || generation !== stamp.generation))
        throw Error("目录授权已变化，请重新打开流程。");
      if (!model.nodes.length) throw Error("请先添加节点。");
      const definition = parse();
      const abort = new AbortController();
      setFollow(false);
      setController(abort);
      const next = await api<Report>(
        "flows.run",
        {
          definition,
          reviewed: Object.fromEntries((approved ?? []).map((n) => [n.id, n.code])),
          file_sha: dirty ? undefined : stamp?.sha,
          target,
          resume: reuse ? report?.id : undefined,
        },
        abort.signal,
      ).finally(() => setController(undefined));
      setReport(next);
      if (next.results.length !== next.planned) setNotice("执行未完成，请先核对已保存的快照。");
      setRan(text);
      setReuse(false);
      const issue = next.results.find(
        (r) => r.status === "failed" || r.status === "waiting" || r.status === "review",
      );
      setActive(issue?.id ?? target ?? next.results.at(-1)?.id ?? "");
      setTab(issue?.status === "waiting" ? "配置" : "结果");
      void sources.refetch();
    });
  }
  function handoff(schedule = false) {
    const state = useWorkspaceStore.getState();
    const draft = selectActiveWorkbench(state).draftInput;
    const instruction = schedule
      ? "请为这份流程拟定持续任务，先与我确认周期、检查规则和通知条件。"
      : "请核对字段含义、关联粒度和验证结果，继续分析。保留证据，必要时修正项目流程并用交互视图展示。";
    const info = [
      instruction,
      "使用 data-exploration Skill 的流程约定。",
      !dirty && stamp ? "项目流程 " + path + " · SHA256 " + stamp.sha : "当前流程草稿 " + JSON.stringify(parse()),
      node ? "当前节点 " + node.id + " · " + node.grain : "",
      ...(comparison.length ? ["对照运行 " + report?.comparison?.base_run, ...comparison] : []),
      result
        ? "上次运行 " + report?.id + "（" + (stale ? "历史版本" : "当前版本") + "）" + JSON.stringify(result)
        : "",
    ]
      .filter(Boolean)
      .join("\n");
    state.setDraftInput([draft, info].filter(Boolean).join("\n"));
    setNotice("已加入对话草稿，核对后发送。");
  }
  const python = node?.kind === "python";
  return (
    <section className="prep" aria-label="数据准备工作台">
      {review && (
        <dialog
          className="prep-review"
          ref={(el) => {
            if (el && !el.open) el.showModal();
          }}
          onCancel={() => setReview(undefined)}
        >
          <h3>审核本次 Python 节点</h3>
          <p>
            程序以当前用户权限在本机运行，可读写文件并访问网络。请只运行你信任的代码。命中复用快照的节点会跳过执行。
          </p>
          <pre>{params}</pre>
          {review.nodes.map((n) => (
            <section key={n.id}>
              <strong>
                {n.id} ← {n.inputs.join("、")}
              </strong>
              <pre>{n.code}</pre>
            </section>
          ))}
          <div className="prep-row">
            <button onClick={() => setReview(undefined)}>取消</button>
            <button className="prep-primary" onClick={() => run(review.target, review.nodes)}>
              允许本次运行
            </button>
          </div>
        </dialog>
      )}
      {controller && <button onClick={() => controller.abort()}>停止本次执行</button>}
      <fieldset disabled={!!busy}>
        <div className="prep-row prep-bar">
          <select aria-label="打开项目流程" value="" onChange={(e) => open(e.target.value)}>
            <option value="" disabled>
              打开流程
            </option>
            {list.data?.entries
              .filter((f) => !f.is_dir && f.name.endsWith(".flow.json"))
              .map((f) => (
                <option key={f.name}>{f.name}</option>
              ))}
          </select>
          <button onClick={() => open("")}>新建</button>
          <input
            aria-label="流程名称"
            value={model.flow}
            disabled={!!stamp}
            onChange={(e) => setModel({ ...model, flow: e.target.value })}
          />
          <button onClick={save} disabled={!generation || !dirty}>
            保存{dirty ? " •" : ""}
          </button>
          <button
            disabled={!model.nodes.length}
            onClick={() => {
              const next = { ...model, flow: blank().flow };
              setFollow(false);
              setModel(next);
              setStamp(undefined);
              setReport(undefined);
              setReuse(false);
            }}
          >
            复制
          </button>
          <button disabled={!node} onClick={() => run(active)}>
            运行至此
          </button>
          <button className="prep-primary" disabled={!model.nodes.length} onClick={() => run()}>
            <PlayIcon size={14} />
            运行全部
          </button>
        </div>
        <div className="prep-row prep-tools">
          <select aria-label="新增类型" value={kind} onChange={(e) => setKind(e.target.value as Step["kind"])}>
            {Object.entries(kinds).map(([key, title]) => (
              <option key={key} value={key}>
                {title}
              </option>
            ))}
          </select>
          <input
            placeholder="节点 ID / SQL 表名"
            aria-label="新节点 ID"
            value={alias}
            onChange={(e) => setAlias(e.target.value)}
          />
          <button onClick={add}>＋ 添加</button>
          <button
            onClick={() => {
              replaceNodes(layout(model.nodes));
              setEpoch(epoch + 1);
            }}
          >
            整理
          </button>
          <button
            onClick={() =>
              void action("刷新", async () => {
                await Promise.all([sources.refetch(), binding.refetch(), list.refetch()]);
              })
            }
          >
            刷新
          </button>
          {latest?.actor === "pi" && latest.file_sha && (
            <button
              aria-pressed={watching && stamp?.sha === latest.file_sha}
              onClick={() => open(latest.flow + ".flow.json")}
            >
              Pi · {latest.flow} · {latest.running ?? (latest.cancelled ? "已取消" : "查看结果")}
            </button>
          )}
          {report && (
            <label>
              <input type="checkbox" checked={reuse} onChange={(e) => setReuse(e.target.checked)} />
              复用此次成功快照
            </label>
          )}
        </div>
        {!generation && !binding.isLoading && <small>绑定项目文件夹后可保存流程。查询快照归属当前会话。</small>}
        <div className="prep-canvas" data-compact={expand}>
          {model.nodes.length ? (
            <Canvas
              key={epoch}
              nodes={model.nodes}
              active={active}
              results={running?.results ?? []}
              running={running?.running}
              busy={!!busy}
              select={select}
              patch={patch}
              connect={connect}
            />
          ) : (
            <div className="prep-start">
              <GitBranchIcon size={28} />
              <strong>从一份数据开始</strong>
              <p>添加数据库或当前会话的数据集。选择上游后添加处理节点，或拖动端口连接多个来源。</p>
            </div>
          )}
        </div>
        <div className="prep-row prep-bar">
          <select value={active} aria-label="当前节点" onChange={(e) => select(e.target.value)}>
            {model.nodes.map((n) => (
              <option key={n.id}>{n.id}</option>
            ))}
          </select>
          <button aria-pressed={expand} onClick={() => setExpand(!expand)}>
            {expand ? "恢复画布" : "展开面板"}
          </button>
          {tabs.map((t) => (
            <button key={t} aria-pressed={tab === t} onClick={() => setTab(t)}>
              {t}
            </button>
          ))}
          <button disabled={!model.nodes.length} onClick={() => void action("准备草稿", async () => handoff())}>
            交给 Pi
          </button>
          <button disabled={!stamp || dirty} onClick={() => void action("准备草稿", async () => handoff(true))}>
            持续任务
          </button>
        </div>
        {(busy || notice || stale) && (
          <div className="prep-status" role="status">
            {controller && running?.running ? "正在运行 · " + running.running : busy || notice}{" "}
            {stale ? "显示历史结果，当前定义尚未重跑。" : ""}
          </div>
        )}
        <div className="prep-inspector">
          {tab === "参数" && (
            <label>
              流程参数 · SQL 中用 $name，Python 中用 params["name"] 引用，填写 JSON 对象，不要保存凭据。
              <textarea value={params} onChange={(e) => setParams(e.target.value)} rows={6} />
            </label>
          )}
          {tab === "记录" && (
            <>
              <p>最近 12 次 · 当前会话 · {model.flow}</p>
              {history.isError && <p>无法加载历史。</p>}
              {history.data?.runs.map((r) => (
                <button
                  key={r.id}
                  className="prep-log"
                  onClick={() => {
                    setFollow(false);
                    setReport(r);
                    setRan("");
                    setReuse(false);
                    setActive(r.results.find((item) => item.error)?.id ?? r.results.at(-1)?.id ?? "");
                    setTab("结果");
                  }}
                >
                  {r.actor === "pi" ? "Pi" : "手动"} ·{" "}
                  {r.cancelled ? "已取消" : r.running ? "执行中 · " + r.running : ""}{" "}
                  {new Date(r.started).toLocaleString()} · {r.target ?? "全部"} · {r.results.length}/{r.planned} ·{" "}
                  运行 {r.id.slice(0, 8)} · 版本 {r.revision.slice(0, 8)} ·{" "}
                  {r.results.map((item) => item.id + " " + labels[item.status]).join(" / ")}
                </button>
              ))}
            </>
          )}
          {tab === "结果" && (
            <>
              <div className="prep-row">
                {report?.results.map((item) => (
                  <button aria-pressed={item.id === active} key={item.id} onClick={() => setActive(item.id)}>
                    {item.id} · {labels[item.status]}
                  </button>
                ))}
              </div>
              {comparison.length > 0 && (
                <details open>
                  <summary>与运行 {report?.comparison?.base_run.slice(0, 8)} 对照</summary>
                  {comparison.map((note) => <p key={note}>{note}</p>)}
                </details>
              )}
              {result ? (
                <Output
                  key={report?.id + ":" + active}
                  api={api}
                  result={result}
                  profile={node?.kind === "profile"}
                />
              ) : (
                <p>运行后查看字段、样本与验证结果。</p>
              )}
            </>
          )}
          {tab === "配置" && node && (
            <>
              <div className="prep-row">
                <strong>{kinds[node.kind]}</strong>
                <input
                  placeholder="数据粒度与业务口径，例如每个门店每天一行"
                  aria-label="粒度与口径"
                  value={node.grain}
                  maxLength={512}
                  onChange={(e) => patch(active, { grain: e.target.value })}
                />
                <button
                  onClick={() => {
                    replaceNodes(
                      model.nodes
                        .filter((n) => n.id !== active)
                        .map((n) => ({ ...n, inputs: n.inputs.filter((p) => p !== active) })),
                    );
                    select(model.nodes.find((n) => n.id !== active)?.id ?? "");
                  }}
                >
                  删除节点
                </button>
              </div>
              {node.kind === "source" || node.kind === "dataset" ? (
                <>
                  {node.kind === "dataset" && (
                    <>
                      <FileSource
                        api={api}
                        session={session}
                        prepare={(body) =>
                          void action("正在准备表格", async () => {
                            const ref = await api<Ref>("flows.import", body);
                            const state = useWorkspaceStore.getState();
                            const admitted = selectActiveWorkbenchReferences(state).find(
                              (r) => r.object?.id === (body as { attachment_id: string }).attachment_id,
                            );
                            if (admitted) state.removeWorkbenchReference(admitted);
                            patch(active, ref);
                            setSearch("");
                            void sources.refetch();
                          })
                        }
                      />
                      <DatasetColumns api={api} node={node} />
                    </>
                  )}
                  {node.kind === "dataset" && (
                    <input
                      placeholder="按名称或字段查找数据集"
                      value={search}
                      onChange={(e) => setSearch(e.target.value)}
                    />
                  )}
                  <select
                    aria-label="选择输入"
                    value={node.database_id}
                    onChange={(e) => {
                      const item = sourceList?.find((s) => s.database_id === e.target.value);
                      if (!item) return;
                      const ref = { database_id: item.database_id, resource_version: item.resource_version };
                      const sameSource = (n: Step) =>
                        n.kind === "source" &&
                        n.database_id === node.database_id &&
                        n.resource_version === node.resource_version;
                      const count = model.nodes.filter(sameSource).length;
                      if (
                        node.kind === "source" &&
                        node.database_id &&
                        count > 1 &&
                        window.confirm(
                          "将原来共用该来源的 " +
                            count +
                            " 个节点都改用「" +
                            item.name +
                            "」？取消则只更改当前节点。",
                        )
                      ) {
                        replaceNodes(model.nodes.map((n) => (sameSource(n) ? { ...n, ...ref } : n)));
                      } else patch(active, ref);
                    }}
                  >
                    <option value="" disabled>
                      {node.kind === "source" ? "选择只读开发或测试库" : "选择会话数据集"}
                    </option>
                    {node.database_id && !sourceList?.some((s) => s.database_id === node.database_id) && (
                      <option value={node.database_id} disabled>
                        原输入 · {node.database_id}（请核对版本或重新选择）
                      </option>
                    )}
                    {sourceList?.map((item) => (
                      <option key={item.database_id} value={item.database_id}>
                        {item.name} {item.dialect && "· " + item.dialect}{" "}
                        {item.row_count != null ? item.row_count + " 行 · " + item.database_id.slice(-6) : ""}
                      </option>
                    ))}
                  </select>
                  {sources.isError && <p role="alert">无法读取会话来源，请检查项目与数据扩展。</p>}
                  {node.database_id && node.kind === "source" && (
                    <Catalog
                      key={node.database_id}
                      api={api}
                      node={node}
                      dialect={sourceList?.find((s) => s.database_id === node.database_id)?.dialect}
                      change={(code) => patch(active, { code })}
                    />
                  )}
                </>
              ) : (
                <div className="prep-row">
                  输入
                  {node.inputs.map((p) => (
                    <button
                      key={p}
                      title="断开输入"
                      onClick={() => patch(active, { inputs: node.inputs.filter((i) => i !== p) })}
                    >
                      {p} ×
                    </button>
                  ))}
                  <select aria-label="连接上游" value="" onChange={(e) => connect(e.target.value, active)}>
                    <option value="" disabled>
                      连接上游
                    </option>
                    {model.nodes
                      .filter((n) => n.id !== active && !node.inputs.includes(n.id))
                      .map((n) => (
                        <option key={n.id}>{n.id}</option>
                      ))}
                  </select>
                </div>
              )}
              {node.inputs.length > 0 && node.kind !== "profile" && (
                <Inputs
                  key={active + ":" + node.inputs.join(",")}
                  api={api}
                  node={node}
                  refs={parents}
                  sources={model.nodes}
                  change={(code) => patch(active, { code })}
                />
              )}
              {node.kind === "profile" ? (
                <Keys
                  key={active + ":" + node.inputs.join(",")}
                  join={(code) => {
                    const id = "join_" + crypto.randomUUID().slice(0, 8);
                    replaceNodes(layout([...model.nodes, { ...node, id, kind: "sql", code, keys: [], grain: "" }]));
                    select(id);
                    setReuse(true);
                    setEpoch(epoch + 1);
                  }}
                  check={(code) => {
                    const id = "check_" + crypto.randomUUID().slice(0, 8);
                    replaceNodes(
                      layout([
                        ...model.nodes,
                        { ...node, id, kind: "check", code, keys: [], grain: "按键核对覆盖、重复和差异" },
                      ]),
                    );
                    select(id);
                    setReuse(true);
                    setEpoch(epoch + 1);
                  }}
                  sources={node.inputs.flatMap((id) => model.nodes.filter((n) => n.id === id))}
                  api={api}
                  node={node}
                  parents={parents}
                  change={(keys) => patch(active, { keys })}
                />
              ) : (
                node.kind !== "dataset" && (
                  <>
                    {python && node.database_id && (
                      <button onClick={() => patch(active, { database_id: "", resource_version: "" })}>
                        解除外部结果，切换至本机执行
                      </button>
                    )}
                    {python && node.inputs.length > 0 && !node.code && (
                      <button
                        onClick={() =>
                          patch(active, { code: 'df = inputs["' + node.inputs[0] + '"].to_pandas()\nresult = df' })
                        }
                      >
                        从首个输入创建 Pandas 程序
                      </button>
                    )}
                    <small>
                      {python
                        ? node.database_id
                          ? "已绑定外部回导，执行未经验证。"
                          : "inputs[节点 ID] 是 Arrow Table，params 提供参数。请将 Pandas、Polars DataFrame 或 Arrow Table 赋给 result。"
                        : node.kind === "source"
                          ? "使用来源方言并明确列名。按查询范围完整捕获，超过本地预算会停止。"
                          : node.kind === "check"
                            ? "DuckDB · 返回异常行。存在异常或窗口不完整时阻止下游执行。"
                            : "DuckDB · 使用上游 ID 作为表名，必须引用所有输入。"}
                    </small>
                    <Editor
                      key={active + ":" + epoch}
                      python={python}
                      code={node.code}
                      onChange={(code) => patch(active, { code })}
                    />
                  </>
                )
              )}
            </>
          )}
        </div>
      </fieldset>
    </section>
  );
}
