const ATTACHMENT_KIND = "dbfox.core.attachment";
const VIEW_TYPE = "dbfox.data.tabular-file";

export function registerTabularFilePreview(host, React) {
  const h = React.createElement;

  function TabularFileDock({ view }) {
    const object = view.target?.type === "object" ? view.target.object : null;
    const attachmentId = object?.id;
    const sourceHash = object?.version;
    const { projectId, sessionId } = view;
    const key = JSON.stringify([projectId, sessionId, attachmentId, sourceHash]);
    const [state, setState] = React.useState(null);

    React.useEffect(() => {
      const controller = new AbortController();
      async function load() {
        try {
          if (!sessionId || !attachmentId || object?.kind !== ATTACHMENT_KIND) throw new Error("附件会话或身份无效。");
          const data = await host.operations.invoke("tabular_files.preview", {
            attachment_id: attachmentId, source_hash: sourceHash,
          }, { sessionId, projectId, signal: controller.signal });
          if (data.source?.attachment_id !== attachmentId || data.source?.content_sha256 !== sourceHash) {
            throw new Error("预览与附件版本不一致。");
          }
          if (!controller.signal.aborted) setState({ key, data });
        } catch (error) {
          if (!controller.signal.aborted) setState({ key, error: error instanceof Error ? error.message : "附件无法预览。" });
        }
      }
      void load();
      return () => controller.abort();
    }, [key, sessionId, projectId, attachmentId, sourceHash, object?.kind]);

    const current = state?.key === key ? state : null;
    if (current?.error) return h("div", { className: "dbfox-data-table__status is-error", role: "alert" }, current.error);
    if (!current?.data) return h("div", { className: "dbfox-data-table__status", role: "status" }, "正在读取表格样本…");
    const { columns, sample_rows: rows, truncated } = current.data;
    return h("section", { className: "dbfox-data-table", "aria-label": "表格文件预览" },
      h("div", { className: "dbfox-data-table__notice" }, truncated ? "部分行或字段未显示" : "文件样本"),
      h("div", { className: "dbfox-data-table__scroll", tabIndex: 0, role: "region", "aria-label": "字段与样本行" },
        h("table", null,
          h("thead", null, h("tr", null, ...columns.map(column =>
            h("th", { key: column.name, scope: "col" }, column.name, " · ", column.type),
          ))),
          h("tbody", null, ...rows.map((row, index) => h("tr", { key: index },
            ...columns.map(column => h("td", { key: column.name }, row[column.name] ?? "NULL")),
          ))),
        ),
      ),
    );
  }

  host.dockViews.register({
    viewType: VIEW_TYPE, attachmentExtensions: ["csv", "json", "jsonl", "parquet"], preferredWidth: 640,
    icon: () => h(host.ui.ResourceIcon, { kind: "table", size: 16 }), resolveTitle: view => view.title,
    isVisible: (view, context) => (!view.projectId || view.projectId === context.activeProjectId) && view.stateKey === context.workbenchScopeId,
    render: view => h(TabularFileDock, { view }),
  });
  return (source, sessionId) => host.dockViews.open({
    viewKey: `attachment:${sessionId}:${source.attachment_id}`, viewType: VIEW_TYPE,
    title: `原始文件 · ${source.format.toUpperCase()}`, closeable: true,
    sessionId, stateKey: host.workbench.currentScopeId(),
    target: { type: "object", object: { kind: ATTACHMENT_KIND, id: source.attachment_id, version: source.content_sha256 } },
  });
}
