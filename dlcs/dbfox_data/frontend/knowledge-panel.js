function ensureStylesheet() {
  if (typeof document === "undefined" || import.meta.url.startsWith("data:")) return;
  if (document.querySelector('link[data-dbfox-dlc="dbfox.data.knowledge"]')) return;
  const link = document.createElement("link");
  link.href = new URL("./knowledge-panel.css", import.meta.url).href;
  link.rel = "stylesheet";
  link.dataset.dbfoxDlc = "dbfox.data.knowledge";
  document.head.appendChild(link);
}

const memoryLabels = { observation: "AI 观察", hypothesis: "AI 推测 · 待验证", confirmed: "项目已确认" };

export function CatalogKnowledgePanel({ React, host, projectId, detail, onChange }) {
  const h = React.createElement;
  const [selected, setSelected] = React.useState(null);
  const [saving, setSaving] = React.useState(false);
  const [failed, setFailed] = React.useState(false);
  React.useEffect(ensureStylesheet, []);
  if (!detail.memory?.length) return null;

  async function withdraw(item) {
    if (saving) return;
    setSaving(true);
    setFailed(false);
    try {
      await host.operations.invoke("catalog.review", {
        database_id: detail.database_id, table_id: detail.table.id,
        resource_version: detail.resource_version, catalog_revision: detail.catalog_revision,
        term: item.topic, action: "withdraw", expected_revision: item.revision,
      }, { projectId });
      onChange();
    } catch {
      setFailed(true);
    } finally {
      setSaving(false);
    }
  }

  return h("details", { className: "dbfox-data-knowledge" },
    h("summary", null, "分析笔记", h("span", null, detail.memory.length)),
    detail.memory.map((item, index) => h("article", { key: index },
      h("header", null, h("strong", null, item.topic), h("span", null, memoryLabels[item.kind])),
      h("p", null, item.statement),
      h("small", null, `适用范围：${item.applies_to}`),
      h("small", null, `依据：${item.basis} · ${item.recorded_at.slice(0, 10)}`),
      item.kind === "confirmed" && (selected !== item
        ? h("button", { type: "button", disabled: saving, onClick: () => { setSelected(item); setFailed(false); } }, "撤回共享")
        : h("footer", null,
          h("span", null, "后续分析将不再引用这条口径。"),
          h("button", { type: "button", disabled: saving, onClick: () => setSelected(null) }, "取消"),
          h("button", { type: "button", disabled: saving, onClick: () => void withdraw(item) }, "确认撤回"),
          failed && h("span", { role: "alert" }, "撤回未完成，请重新打开表查看最新状态。"))))));
}
