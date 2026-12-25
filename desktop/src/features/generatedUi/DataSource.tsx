import { useEffect, useEffectEvent, useImperativeHandle, type Ref, useRef, useState } from "react";
import { Button } from "../../components/ui";
import { PAGE_SIZE, readSnapshotPage, type ArtifactSnapshotBinding } from "../conversation/workspace/inlineSnapshot";
import { inputKey, queryValues, parameters, type DataSpec, type State, type Values } from "./template";
import { queryApplication, type QueryGrant, readColumnarPage, readWorkspaceRows } from "./workspace";

export type Page = { rows: Values[]; total: number; query: string; n: number; fingerprint?: string; observedAt?: string; version?: string };

export type ReadState = Page | "review" | "loading" | "error";
export type DataControl = { read: (page?: number) => void };
type Props = { ref?: Ref<DataControl>; alias: string; spec: DataSpec; state: State; binding?: ArtifactSnapshotBinding | null;
  session?: string; project?: string | null; generation?: string; page?: Page; publish: (page?: ReadState) => void };

export function DataSource({ref, alias, spec, state, binding, session, project, generation, page, publish}: Props) {
  const paged = !spec.query && (!spec.delivery || spec.delivery === "page");
  const complete = !!spec.query || spec.delivery === "complete";
  const filters = parameters(spec, state);
  const query = inputKey(spec, state);
  const grant = useRef<QueryGrant | undefined>(undefined);
  const [review, setReview] = useState<{sql: string; approval: string}>();
  const pending = useRef<AbortController | null>(null);
  const scheduled = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const active = useRef(false);
  const pinned = useRef(generation);
  const version = useRef<string | undefined>(undefined);
  useImperativeHandle(ref, () => ({
    read(target?: number) {
      if (!active.current || pending.current || !page || (target !== undefined &&
        (!paged || target < 1 || (target - 1) * PAGE_SIZE >= page.total || target === page.n))) return;
      clearTimeout(scheduled.current);
      scheduled.current = setTimeout(() => { if (active.current) void load(target ?? 1, target === undefined); }, 240);
    },
  }));
  const [status, setStatus] = useState("");
  const [loading, setLoading] = useState(false);
  function clear() {
    clearTimeout(scheduled.current);
    active.current = false;
    pending.current?.abort();
    pending.current = null;
    pinned.current = generation;
    version.current = undefined;
    grant.current = undefined;
    setReview(undefined);
    publish();
    setStatus("");
    setLoading(false);
  }
  async function load(n: number, fresh = false, explicit = false) {
    if (!spec.fields) return;
    clearTimeout(scheduled.current);
    active.current = true;
    pending.current?.abort();
    const controller = new AbortController();
    pending.current = controller;
    const signal = controller.signal;
    publish("loading");
    setLoading(true);
    setStatus("");
    try {
      let result: Omit<Page, "n" | "query"> & { generation?: string };
      if (spec.query && project) {
        const reply = await queryApplication(project, session, spec, queryValues(spec, state), grant.current, signal);
        signal.throwIfAborted();
        grant.current ??= {version: reply.resourceVersion};
        if (reply.review_sql) {
          active.current = false;
          setReview({sql: reply.review_sql, approval: reply.fingerprint});
          publish("review");
          return;
        }
        if (!reply.rows) throw Error();
        result = {rows: reply.rows, total: reply.rows.length, version: reply.version,
          observedAt: reply.observed_at, fingerprint: reply.fingerprint};
      } else if (binding && complete) {
        const rows: Values[] = [];
        let total: number | undefined;
        let bytes = 0;
        for (let i = 1; ; i++) {
          const part = await readSnapshotPage(binding, spec.fields, signal, i, filters, spec.sort, 500);
          if (total !== undefined && part.total !== total) throw Error();
          total = part.total;
          bytes += new TextEncoder().encode(JSON.stringify(part.rows)).length;
          if (bytes > 4 * 1024 * 1024) throw Error();
          rows.push(...part.rows);
          if (rows.length === total) break;
          if (!part.rows.length || rows.length > total) throw Error();
        }
        result = {rows, total};
      } else if (binding) result = await readSnapshotPage(binding, spec.fields, signal, n, filters, spec.sort);
      else if (spec.file && project) {
        const expected = fresh ? undefined : version.current;
        const scope = explicit ? generation : pinned.current;
        if (spec.file.endsWith(".json")) {
          const data = await readWorkspaceRows(session, project, spec.file, spec.fields, signal, scope);
          if (expected && data.sha !== expected) throw Error();
          result = { rows: complete ? data.rows : data.rows.slice((n - 1) * PAGE_SIZE, n * PAGE_SIZE), total: data.rows.length, generation: data.generation, version: data.sha };
        } else result = await readColumnarPage(session, project, { path: spec.file, fields: spec.fields,
          delivery: spec.delivery, sample_size: spec.sampleSize, filters, sort: spec.sort, measures: spec.measures, page: n, page_size: PAGE_SIZE, version: expected }, signal, scope);
      } else throw Error();
      if (signal.aborted) return;
      const expected = paged ? Math.min(PAGE_SIZE, result.total - (n - 1) * PAGE_SIZE)
        : Math.min(spec.sampleSize ?? result.total, result.total);
      if (!Number.isSafeInteger(result.total) || result.total < 0 || result.rows.length !== expected) throw Error();
      pinned.current = result.generation;
      version.current = result.version;
      publish({ ...result, n, query });
    } catch {
      if (!signal.aborted) {
        active.current = false;
        publish("error");
        if (spec.query) grant.current = undefined;
        setStatus(spec.query ? "查询未完成。请检查数据库授权、参数、输出列及结果大小。" : complete ? "未能取得完整结果。请核对权限、版本和字段，或先聚合、缩小范围。" : "无法核对数据版本、字段类型或读取权限。");
      }
    } finally {
      if (pending.current === controller) { pending.current = null; setLoading(false); }
    }
  }
  const refresh = useEffectEvent(() => { if (active.current) void load(1); });
  useEffect(() => {
    if (!active.current) return;
    pending.current?.abort();
    scheduled.current = setTimeout(() => refresh(), 240);
    return () => clearTimeout(scheduled.current);
  }, [query]);
  useEffect(() => () => {
    active.current = false;
    clearTimeout(scheduled.current);
    pending.current?.abort();
  }, []);
  if (!binding && !((spec.file || spec.query) && project && (session || generation))) return <span role="status">当前上下文没有可用的数据授权，未读取数据。</span>;
  const columns = [...(spec.fields ?? []), ...Object.values(spec.measures ?? {}).map(m => m.op + "(" + m.field + ")")];
  return <div className="gui-bar">
    {spec.query && <details open={review ? true : undefined} className="gui-query">
      <summary>只读查询 · {spec.query.database} · {columns.join(", ")}</summary>
      <pre>{spec.query.sql}</pre>
      <code>{query}</code>
      {review && <><p>请确认以下只读语句。确认后，此视图可调整上述参数并重新查询。</p><pre>{review.sql}</pre></>}
    </details>}
    <span title={columns.join(", ")}>{alias !== "rows" && alias + " · "}{binding ? "快照 v" + binding.version + " · " + binding.rowCount + " 行" :
      spec.query ? (page?.observedAt ? new Date(page.observedAt).toLocaleTimeString() : "数据库") : "项目文件 " + spec.file + (page?.version ? " · " + page.version.slice(0, 10) : "")}
      {" · "}{page ? (page.total === 0 ? "没有匹配行" : spec.delivery === "sample" ?
        "抽样 " + page.rows.length + " / " + page.total + " 行" : complete ? "完整结果 · " + page.total + " 行" : "匹配 " + page.total + " 行 · 第 " + page.n + " 页，仅计算本页")
        : loading ? "读取中…" : "未载入"}</span>
    {review ? <>
      <Button size="sm" variant="outline" onClick={() => {
        if (!grant.current) return;
        grant.current.approval = review.approval;
        setReview(undefined);
        void load(1);
      }}>确认此查询</Button>
      <Button size="sm" variant="ghost" onClick={clear}>取消</Button>
    </> : loading ? <Button size="sm" variant="ghost" onClick={clear}>取消读取</Button> :
      <Button size="sm" variant="outline" onClick={() => load(1, true, true)}>{page ? "重新读取" : spec.query ? "运行查询" : "读取数据"}</Button>}
    {page && paged && <>
      <Button size="sm" variant="ghost" disabled={page.n === 1} onClick={() => load(page.n - 1)}>上一页</Button>
      <Button size="sm" variant="ghost" disabled={page.n * PAGE_SIZE >= page.total} onClick={() => load(page.n + 1)}>下一页</Button>
    </>}
    {page && <Button size="sm" variant="ghost" onClick={clear}>清除数据</Button>}
    {status && <span role="alert">{status}</span>}
  </div>;
}
