const REPORT_TYPE = "dbfox.ecommerce.target_comparison";
let host;
let React;
const h = (...args) => React.createElement(...args);

function decimalText(value) {
  if (value == null) return "—";
  const [whole, fraction] = String(value).split(".");
  return whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",") + (fraction == null ? "" : `.${fraction}`);
}

function sourceButton(source, context, label) {
  return h("button", { key: source.read_id, type: "button", className: "dbfox-commerce__source",
    disabled: !context.openArtifact,
    onClick: () => context.openArtifact?.({ id: source.artifact_id, title: source.title }), title: `${source.title} · ${source.read_at}` },
  h(host.ui.ResourceIcon, { kind: "table", size: 15 }), `${label} · ${source.title}`);
}

function Report({ report, context }) {
  const totals = report.totals;
  const compact = context.surface === "inline";
  const rows = report.findings.slice(0, compact ? 3 : report.findings.length);
  const metrics = totals ? [
    ["可比实际", decimalText(totals.comparable_actual)],
    ["可比目标", decimalText(totals.comparable_target)],
    ["金额差异", decimalText(totals.comparable_gap)],
    ["目标达成率", totals.attainment_percent == null ? "—" : `${decimalText(totals.attainment_percent)}%`],
  ] : [];
  return h("section", { className: "dbfox-commerce", "aria-label": "经营目标对比" },
    h("header", { className: "dbfox-commerce__heading" },
      h("div", null, h("h2", null, report.request.metric_label),
        h("p", null, `${report.request.period_start} — ${report.request.period_end_exclusive}（结束日不含） · ${report.request.currency}`)),
      h("span", { className: "dbfox-commerce__status" },
        { ready: "已计算", partial: "部分可比", blocked: "需核对数据" }[report.status])),
    metrics.length > 0 && h("dl", { className: "dbfox-commerce__metrics" },
      ...metrics.map(([label, value]) => h("div", { key: label }, h("dt", null, label), h("dd", null, value)))),
    ...report.issues.map((issue, index) => h("p", { key: index, className: "dbfox-commerce__notice" },
      issue.message, issue.row ? `（${issue.source === "actual" ? "实际" : "目标"}第 ${issue.row} 行）` : "")),
    rows.length > 0 && h("div", { className: "dbfox-commerce__table-scroll", tabIndex: 0, "aria-label": "维度目标差异表" },
      h("table", null,
        h("caption", null, `优先关注的商品或品类 · ${totals.comparable_groups}/${totals.total_groups} 个维度可比`),
        h("thead", null, h("tr", null, ...["商品 / 品类", "实际", "目标", "目标缺口", "达成率"].map(label => h("th", { key: label, scope: "col" }, label)))),
        h("tbody", null, ...rows.map(row => h("tr", { key: row.dimension },
          h("th", { scope: "row" }, row.dimension,
            row.status !== "comparable" && h("small", null, row.status === "missing_actual" ? "缺少实际值" : "缺少目标")),
          h("td", null, decimalText(row.actual)), h("td", null, decimalText(row.target)),
          h("td", null, decimalText(row.shortfall)),
          h("td", null, row.attainment_percent == null ? "—" : `${decimalText(row.attainment_percent)}%`))))),
    ),
    report.omitted_groups > 0 && h("p", { className: "dbfox-commerce__muted" }, `另有 ${report.omitted_groups} 个维度未在明细中展开；汇总按全部可比维度计算。`),
    h("nav", { className: "dbfox-commerce__sources", "aria-label": "计算来源" }, ...report.sources.map((source, index) => sourceButton(source, context, index === 0 ? "实际" : "目标"))),
    !compact && h("details", { className: "dbfox-commerce__details" }, h("summary", null, "口径与来源"),
      ...report.limitations.map(text => h("p", { key: text }, text)),
      ...report.sources.map(source => h("p", { key: source.read_id }, `${source.title} · ${source.consistency === "live_reexecution" ? "报告计算时读取；查看来源会重新查询" : "固定快照"} · ${source.read_at}`))),
  );
}

export function register(extensionHost) {
  host = extensionHost;
  React = globalThis.__DBFOX_EXTENSION_HOST__?.React;
  if (!React) throw new Error("DBFox React runtime is unavailable");
  if (!document.querySelector('link[data-dbfox-dlc="dbfox.ecommerce"]')) {
    const link = document.createElement("link");
    link.rel = "stylesheet"; link.href = new URL("./index.css", import.meta.url).href;
    link.dataset.dbfoxDlc = "dbfox.ecommerce"; document.head.appendChild(link);
  }
  host.artifactViews.register({
    id: "dbfox.ecommerce.report", title: "目标对比", priority: 50, surfaces: ["inline", "workspace"],
    artifactTypes: [{ type: REPORT_TYPE, schemaVersions: [1] }],
    parsePayload(value) {
      if (!value || !["ready", "partial", "blocked"].includes(value.status) || !value.request ||
          !Array.isArray(value.sources) || !Array.isArray(value.issues) || !Array.isArray(value.findings)) throw new Error("经营成果格式无效。");
      return value;
    },
    render: (_artifact, payload, context) => h(Report, { report: payload, context }),
  });
}

export function deactivate() {
  document.querySelectorAll('link[data-dbfox-dlc="dbfox.ecommerce"]').forEach(link => link.remove());
}
