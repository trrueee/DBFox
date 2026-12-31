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
      const confirmed = item.kind === "confirmed";
      await host.operations.invoke(confirmed ? "catalog.review" : "catalog.withdraw_note", {
        database_id: detail.database_id, table_id: detail.table.id,
        resource_version: detail.resource_version, catalog_revision: detail.catalog_revision,
        ...(confirmed ? { term: item.topic, action: "withdraw", expected_revision: item.revision }
          : { note_id: item.note_id }),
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
      item.premise_changed && h("strong", null, "依据已变更或到期，结论待复核"),
      item.query_input_changed && h("small", null, "与上一版相比，查询文本或参数有变化"),
      item.note_id && h("small", null, `笔记 #${item.note_id} · 第 ${item.revision} 版`,
        item.depends_on?.length ? ` · 依赖 ${item.depends_on.map(id => "#" + id).join("、")}` : ""),
      h("p", null, item.statement),
      h("small", null, `适用范围：${item.applies_to}`),
      h("small", null, `依据：${item.basis} · ${item.recorded_at.slice(0, 10)}`),
      (item.kind === "confirmed" || item.note_id) && (selected !== item
        ? h("button", { type: "button", disabled: saving, onClick: () => { setSelected(item); setFailed(false); } },
          item.kind === "confirmed" ? "撤回共享" : "撤回笔记")
        : h("footer", null,
          h("span", null, item.kind === "confirmed" ? "后续分析将不再引用这条口径。" :
            "项目将停止推荐此笔记，依赖它的结论需复核。历史记录仍保留。"),
          h("button", { type: "button", disabled: saving, onClick: () => setSelected(null) }, "取消"),
          h("button", { type: "button", disabled: saving, onClick: () => void withdraw(item) }, "确认撤回"),
          failed && h("span", { role: "alert" }, "撤回未完成，请重新打开表查看最新状态。"))))));
}
