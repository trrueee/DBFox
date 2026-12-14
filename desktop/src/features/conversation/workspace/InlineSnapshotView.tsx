import { useEffect, useRef, useState } from "react";
import { Button } from "../../../components/ui";
import { useConversationStore } from "../../../stores/conversationStore";
import { ArtifactCard } from "../../workspace/artifacts/ArtifactCard";
import { readSnapshot, type SnapshotBinding } from "./inlineSnapshot";

type Page = Awaited<ReturnType<typeof readSnapshot>>;

// A changed conversation context drops the old page synchronously. The server,
// not the Markdown or the local store, still authorizes each fresh opening.
export function InlineSnapshotView({ binding }: { binding: SnapshotBinding }) {
  const scope = useConversationStore(state => {
    const detail = state.detailById[binding.session];
    return detail?.id === binding.session
      ? JSON.stringify([detail.project_id, detail.context_epoch, detail.resource_intents])
      : null;
  });
  return scope === null
    ? <p>会话不可用，未读取快照。</p>
    : <Snapshot key={scope} binding={binding} />;
}

function Snapshot({ binding }: { binding: SnapshotBinding }) {
  const [page, setPage] = useState<Page | "loading" | "failed" | null>(null);
  const pending = useRef<AbortController | null>(null);
  useEffect(() => () => pending.current?.abort(), []);

  async function open() {
    if (pending.current) return;
    const request = new AbortController();
    pending.current = request;
    setPage("loading");
    try {
      const data = await readSnapshot(binding, request.signal);
      if (!request.signal.aborted) setPage(data);
    } catch {
      if (!request.signal.aborted) setPage("failed");
    } finally {
      pending.current = null;
    }
  }

  if (page === "failed") return <p role="status">无法核对快照或读取权限，未展示数据。请查看原回答及证据。</p>;
  const title = binding.mode === "counts" ? "按字段计数" : "筛选明细";
  return (
    <ArtifactCard title={title} tone="table" compact badge={`证据 ${binding.citation} · v${binding.version}`}
      headerAccessory={<Button type="button" size="sm" variant="ghost" disabled={page === "loading"}
        onClick={page ? () => setPage(null) : open}>
        {page === "loading" ? "读取中…" : page ? "收起" : "查看快照"}
      </Button>}>
      {Array.isArray(page) && <LocalFilter binding={binding} page={page} />}
    </ArtifactCard>
  );
}

function LocalFilter({ binding, page }: { binding: SnapshotBinding; page: Page }) {
  const [choice, setChoice] = useState("");
  const groups = [...new Set(page.map(row => row.group))];
  const selected = choice === "" ? page : page.filter(row => row.group === groups[Number(choice)]);
  // Quoted keys and index-based options distinguish "1", 1, "null" and null.
  // Transported decimal strings and identifiers keep their literal digits.
  return <>
    <label className="flex flex-wrap items-center gap-2">按 {binding.group} 筛选
      <select className="artifact-pill max-w-full" value={choice} onChange={e => setChoice(e.target.value)}>
        <option value="">全部</option>
        {groups.map((name, i) => <option key={i} value={i}>{JSON.stringify(name)}</option>)}
      </select>
    </label>
    <p role="status">本页匹配 <strong>{selected.length}</strong> / {page.length} 行
      {page.length < binding.rowCount ? ` · 仅快照前 ${page.length} 行，非全部结果` : " · 已载入整份快照"}</p>
    {binding.mode === "rows" && <div className="hifi-md-table-wrap">
      <table className="hifi-md-table" aria-label="快照本页明细">
        <thead><tr><th scope="col">{binding.group}</th><th scope="col">{binding.value}</th></tr></thead>
        <tbody>{selected.map((row, i) => <tr key={i}>
          <td>{JSON.stringify(row.group)}</td><td>{typeof row.value === "string" && row.value.trim() ? row.value : JSON.stringify(row.value)}</td>
        </tr>)}</tbody>
      </table>
    </div>}
  </>;
}
