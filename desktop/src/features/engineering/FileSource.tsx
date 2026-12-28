import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { listAttachmentsApiV1ConversationsSessionIdAttachmentsGet } from "@/lib/api/generated/sdk.gen";
import { selectActiveWorkbenchReferences, useWorkspaceStore } from "../../stores/workspaceStore";
import { useAttachmentInput } from "../conversation/useAttachmentInput";
import type { Api } from "./flow";

export function FileSource({
  api,
  session,
  prepare,
}: {
  api: Api;
  session: string;
  prepare: (body: object) => void;
}) {
  const refs = useWorkspaceStore(selectActiveWorkbenchReferences);
  const attachment = useAttachmentInput(async () => session, refs);
  const [id, setId] = useState("");
  const [sheet, setSheet] = useState("");
  const [header, setHeader] = useState(1);
  const items = useQuery({
    queryKey: ["prep-attachments", session, refs.map((r) => r.object?.id)],
    retry: false,
    queryFn: async ({ signal }) =>
      (
        await listAttachmentsApiV1ConversationsSessionIdAttachmentsGet({
          path: { session_id: session },
          signal,
          throwOnError: true,
        })
      ).data.filter((f) => f.available && /\.(csv|xlsx|jsonl?|parquet)$/i.test(f.display_name)),
  });
  const file =
    items.data?.find((f) => f.id === id) ?? items.data?.find((f) => !f.first_input_id) ?? items.data?.at(-1);
  const source = { attachment_id: file?.id, source_hash: file?.content_sha256 };
  const excel = !!file?.display_name.toLowerCase().endsWith(".xlsx");
  const sheets = useQuery({
    queryKey: ["prep-sheets", session, source],
    enabled: excel,
    retry: false,
    queryFn: ({ signal }) =>
      api<{ data: { sheets: { name: string; state: string; rows: number }[] } }>(
        "workbooks.metadata",
        source,
        signal,
      ),
  });
  const names = sheets.data?.data.sheets.filter((s) => s.state === "visible");
  const current = names?.find((s) => s.name === sheet) ?? names?.[0];
  return (
    <details className="prep-recipe">
      <summary>从会话文件准备 · CSV、Excel、Parquet、JSON</summary>
      <div className="prep-row">
        <button
          disabled={attachment.busy}
          onClick={async () => {
            await attachment.add();
            setId("");
            setSheet("");
            setHeader(1);
            void items.refetch();
          }}
        >
          添加会话文件
        </button>
        {file && (
          <select
            aria-label="选择文件"
            value={file.id}
            onChange={(e) => {
              setId(e.target.value);
              setSheet("");
              setHeader(1);
            }}
          >
            {items.data?.map((f) => (
              <option key={f.id} value={f.id}>
                {f.display_name} · {f.content_sha256.slice(0, 6)}
              </option>
            ))}
          </select>
        )}
        {excel && (
          <>
            <select aria-label="工作表" value={current?.name ?? ""} onChange={(e) => setSheet(e.target.value)}>
              {names?.map((s) => (
                <option key={s.name} value={s.name}>
                  {s.name} · {s.rows} 行
                </option>
              ))}
            </select>
            <label>
              表头行
              <input type="number" min={1} value={header} onChange={(e) => setHeader(Number(e.target.value))} />
            </label>
          </>
        )}
        {file && (
          <button
            disabled={excel && (!current || header < 1)}
            onClick={() => prepare({ ...source, ...(excel ? { sheet: current?.name, header_row: header } : {}) })}
          >
            保存到会话并用作输入
          </button>
        )}
      </div>
      {(items.isError || sheets.isError || attachment.error) && (
        <p role="alert">{attachment.error || "请核对文件版本和工作表。"}</p>
      )}
      <small>按文件内容生成会话数据集。保存后文件随会话保留，本会话中的 Pi 也可访问。</small>
    </details>
  );
}
