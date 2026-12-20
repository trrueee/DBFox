import { useEffect, useEffectEvent, useRef, useState } from "react";
import { Button } from "../../components/ui";
import { PAGE_SIZE, readSnapshotPage, type ArtifactSnapshotBinding } from "../conversation/workspace/inlineSnapshot";
import { parameters, type DataSpec, type State, type Values } from "./template";
import { readColumnarPage, readWorkspaceRows } from "./workspace";

export type Page = { rows: Values[]; total: number; query: string; n: number; version?: string };

type Props = { alias: string; spec: DataSpec; state: State; binding?: ArtifactSnapshotBinding | null;
  session?: string; project?: string | null; generation?: string; page?: Page; publish: (page?: Page) => void };

export function DataSource({alias, spec, state, binding, session, project, generation, page, publish}: Props) {
  const filters = parameters(spec, state);
  const query = JSON.stringify(filters);
  const pending = useRef<AbortController | null>(null);
  const scheduled = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const active = useRef(false);
  const pinned = useRef(generation);
  const version = useRef<string | undefined>(undefined);
  const [status, setStatus] = useState("");
  const [loading, setLoading] = useState(false);
  function clear() {
    clearTimeout(scheduled.current);
    active.current = false;
    pending.current?.abort();
    pending.current = null;
    pinned.current = generation;
    version.current = undefined;
    publish();
    setStatus("");
    setLoading(false);
  }
  async function load(n: number, fresh = false) {
    if (!spec.fields) return;
    clearTimeout(scheduled.current);
    active.current = true;
    pending.current?.abort();
    const controller = new AbortController();
    pending.current = controller;
    const signal = controller.signal;
    publish();
    setLoading(true);
    setStatus("");
    try {
      let result: Pick<Page, "rows" | "total" | "version"> & { generation?: string };
      if (binding) result = await readSnapshotPage(binding, spec.fields, signal, n, filters, spec.sort);
      else if (spec.file && project) {
        const expected = fresh ? undefined : version.current;
        const scope = fresh ? generation : pinned.current;
        if (spec.file.endsWith(".json")) {
          const data = await readWorkspaceRows(session, project, spec.file, spec.fields, signal, scope);
          if (expected && data.sha !== expected) throw Error();
          result = { rows: data.rows.slice((n - 1) * PAGE_SIZE, n * PAGE_SIZE), total: data.rows.length, generation: data.generation, version: data.sha };
        } else result = await readColumnarPage(session, project, { path: spec.file, fields: spec.fields,
          filters, sort: spec.sort, measures: spec.measures, page: n, page_size: PAGE_SIZE, version: expected }, signal, scope);
      } else throw Error();
      if (signal.aborted) return;
      pinned.current = result.generation;
      version.current = result.version;
      publish({ ...result, n, query });
    } catch {
      if (!signal.aborted) {
        active.current = false;
        setStatus("无法核对数据版本、字段类型或读取权限。");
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
  useEffect(() => () => pending.current?.abort(), []);
  if (!binding && !(spec.file && project && (session || generation))) return <span role="status">当前上下文没有可用的数据授权，未读取数据。</span>;
  const columns = [...(spec.fields ?? []), ...Object.values(spec.measures ?? {}).map(m => m.op + "(" + m.field + ")")];
  return <div className="gui-bar">
    <span title={columns.join(", ")}>{alias !== "rows" && alias + " · "}{binding ? "快照 v" + binding.version + " · " + binding.rowCount + " 行" :
      "项目文件 " + spec.file + (page?.version ? " · " + page.version.slice(0, 10) : "")}
      {" · "}{page ? (page.total === 0 ? "没有匹配行" : "匹配 " + page.total + " 行 · 第 " + page.n + " 页，仅计算本页")
        : loading ? "读取中…" : "未载入"}</span>
    {loading ? <Button size="sm" variant="ghost" onClick={clear}>取消读取</Button> :
      <Button size="sm" variant="outline" onClick={() => load(1, true)}>{page ? "重新读取" : "读取数据"}</Button>}
    {page && <>
      <Button size="sm" variant="ghost" disabled={page.n === 1} onClick={() => load(page.n - 1)}>上一页</Button>
      <Button size="sm" variant="ghost" disabled={page.n * PAGE_SIZE >= page.total} onClick={() => load(page.n + 1)}>下一页</Button>
      <Button size="sm" variant="ghost" onClick={clear}>清除数据</Button>
    </>}
    {status && <span role="alert">{status}</span>}
  </div>;
}
