import { useEffect, useRef, useState } from "react";
import { Button } from "../../components/ui";
import { useConversationStore } from "../../stores/conversationStore";
import { readSnapshotFields, type ArtifactSnapshotBinding } from "../conversation/workspace/inlineSnapshot";
import { ArtifactCard } from "../workspace/artifacts/ArtifactCard";
import type { Surface } from "./protocol";

type Rows = Awaited<ReturnType<typeof readSnapshotFields>>;
type Scalar = Rows[number][string];
const display = (value: Scalar) => value === null ? "空值" : typeof value === "string" ? JSON.stringify(value) : String(value);

export function GeneratedPreview({ surface }: { surface: Surface }) {
  return <section aria-label={surface.title} role="status">
    <strong>{surface.title}</strong>
    <p>正在生成布局，回答交付后可读取数据。</p>
    <ul>{surface.nodes.map(node => <li key={node.id}>{node.type === "text" ? node.text : node.title}</li>)}</ul>
  </section>;
}

export function GeneratedSurface(props: {
  surface: Surface;
  binding: ArtifactSnapshotBinding;
  onOpenSource?: () => void;
  onAsk?: (text: string) => void;
}) {
  const { binding, surface } = props;
  const scope = useConversationStore(state => {
    const detail = state.detailById[binding.session];
    return detail?.id === binding.session
      ? JSON.stringify([detail.project_id, detail.context_epoch, detail.resource_intents]) : null;
  });
  if (scope === null || surface.fields.some(field => !binding.columns.includes(field))) {
    return <p role="status">数据源不可用，未读取数据。</p>;
  }
  return <SurfaceContent key={JSON.stringify([scope, binding.key, surface])} {...props} />;
}

function SurfaceContent({ surface, binding, onOpenSource, onAsk }: Parameters<typeof GeneratedSurface>[0]) {
  const [data, setData] = useState<Rows | "loading" | "failed" | null>(null);
  const [selections, setSelections] = useState<Map<string, number>>(() => new Map());
  const pending = useRef<AbortController | null>(null);
  useEffect(() => () => pending.current?.abort(), []);

  async function open() {
    if (pending.current) return;
    const controller = new AbortController();
    pending.current = controller;
    setData("loading");
    try {
      const rows = await readSnapshotFields(binding, surface.fields, controller.signal);
      if (!controller.signal.aborted) setData(rows);
    } catch {
      if (!controller.signal.aborted) setData("failed");
    } finally { pending.current = null; }
  }

  const rows = Array.isArray(data) ? data : null;
  const groups = new Map(surface.nodes.flatMap(node => node.type === "select" && rows
    ? [[node.id, { field: node.field, values: [...new Set(rows.map(row => row[node.field]))] }] as const] : []));
  const filter = (id?: string | null) => {
    const group = id && groups.get(id);
    const idx = id ? selections.get(id) : undefined;
    return rows && group && idx !== undefined ? rows.filter(row => row[group.field] === group.values[idx]) : rows ?? [];
  };
  return <ArtifactCard title={surface.title} tone="insight" compact badge={`快照 v${binding.version}`}
    headerAccessory={<Button variant="outline" size="sm" type="button" disabled={data === "loading"}
      onClick={rows ? () => { setData(null); setSelections(new Map()); } : open}>
      {data === "loading" ? "读取中…" : rows ? "收起数据" : data === "failed" ? "重试" : "读取数据"}
    </Button>}>
    {data === "failed" && <p role="status">无法核对快照或读取权限，未展示数据。</p>}
    {rows && <p role="status">{rows.length === binding.rowCount ? `共 ${rows.length} 行`
      : `当前视图仅使用快照前 ${rows.length} / ${binding.rowCount} 行，不代表完整结果`}</p>}
    <div className={surface.columns === 1 ? "grid gap-3" : "grid gap-3 md:grid-cols-2"}>
      {surface.nodes.map(node => {
        if (node.type === "text") return <p key={node.id}>{node.text}</p>;
        if (!rows) return <p key={node.id}>{node.title}</p>;
        if (node.type === "select") return <label className="flex flex-wrap items-center gap-2" key={node.id}>{node.title}
          <select className="artifact-pill max-w-full" value={selections.get(node.id) ?? ""} onChange={event => {
            const current = event.target.value;
            setSelections(prior => {
              const next = new Map(prior);
              if (current === "") next.delete(node.id); else next.set(node.id, Number(current));
              return next;
            });
          }}>
            <option value="">全部</option>
            {groups.get(node.id)?.values.map((v, i) => <option key={i} value={i}>{display(v)}</option>)}
          </select></label>;
        const selected = filter(node.where);
        if (node.type === "count") return <p key={node.id}>{node.title}：<strong>{selected.length}</strong></p>;
        if (node.type === "bars") {
          const counts = new Map<Scalar, number>();
          selected.forEach(row => counts.set(row[node.field], (counts.get(row[node.field]) ?? 0) + 1));
          return <section key={node.id} aria-label={node.title}><strong>{node.title}</strong>
            <ul>{Array.from(counts, ([v, n], i) => <li key={i}>{display(v)} <meter min={0} max={selected.length} value={n}
              aria-label={`${node.title}：${display(v)}`} /> {n}</li>)}</ul>
          </section>;
        }
        return <section key={node.id} className="hifi-md-table-wrap"><table className="hifi-md-table" aria-label={node.title}>
          <thead><tr>{node.fields.map(field => <th key={field} scope="col">{field}</th>)}</tr></thead>
          <tbody>{selected.map((row, index) => <tr key={index}>{node.fields.map(field => <td key={field}>{display(row[field])}</td>)}</tr>)}</tbody>
        </table></section>;
      })}
    </div>
    {(onOpenSource || (rows && onAsk)) && <div className="flex flex-wrap gap-2">
      {onOpenSource && <Button variant="ghost" size="sm" type="button" onClick={onOpenSource}>查看来源</Button>}
      {rows && onAsk && <Button variant="ghost" size="sm" type="button"
        onClick={() => onAsk("请核对这个分析界面的数据来源、完整性和结论。")}>请 Agent 核对</Button>}
    </div>}
  </ArtifactCard>;
}
