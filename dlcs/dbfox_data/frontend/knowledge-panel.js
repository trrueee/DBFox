// Product-owned form over the existing project's catalog operations; no model
// call and no persistence of draft input in the renderer.
const states = { candidate: "待确认", confirmed: "已确认", withdrawn: "已撤回" };
const empty = {
  term: "", entity: "", aliases: "", grain: "", meaning: "", time_basis: "",
  unit: "", applies_when: "", source_id: "", expires_on: "", mappings: [], analysis: null,
};

export function reviewPayload(scope, form, revision) {
  const fields = Object.fromEntries(form.mappings.map(({ role, column }) => [role.trim(), column]));
  return {
    ...scope, action: "propose", expected_revision: revision,
    term: form.term.trim(),
    definition: {
      entity: form.entity,
      aliases: form.aliases.split(/[,，]/u).map(x => x.trim()).filter(Boolean),
      grain: form.grain.trim(), meaning: form.meaning.trim(), time_basis: form.time_basis.trim(),
      unit: form.unit.trim(), applies_when: form.applies_when.trim(), source_id: form.source_id.trim(),
      expires_on: form.expires_on || null, fields,
      keys: form.mappings.filter(x => x.key).map(x => x.column),
      ...(form.analysis ? { analysis: form.analysis } : {}),
    },
  };
}

function toForm(event) {
  const { definition: d, term } = event;
  return {
    ...d, term, aliases: d.aliases.join("，"), expires_on: d.expires_on || "",
    mappings: Object.entries(d.fields).map(([role, column]) => ({ role, column, key: d.keys.includes(column) })),
  };
}

function ensureStylesheet() {
  if (typeof document === "undefined") return;
  if (document.querySelector('link[data-dbfox-dlc="dbfox.data.knowledge"]')) return;
  // A production asset uses a file or HTTP module URL. The fixture can load
  // the module from an opaque data: URL and should not attach a stylesheet.
  if (import.meta.url.startsWith("data:")) return;
  const link = document.createElement("link");
  link.href = new URL("./knowledge-panel.css", import.meta.url).href;
  link.rel = "stylesheet";
  link.dataset.dbfoxDlc = "dbfox.data.knowledge";
  document.head.appendChild(link);
}

const grainLabels = { event: "事件", snapshot: "时点快照", interval: "区间汇总", entity: "实体" };
const methodLabels = { sum_in_window: "期间内求和", sum_at_as_of: "只在同一时点求和",
  distinct_in_window: "期间内去重计数", recompute_ratio: "重算分子与分母", not_additive: "不可相加" };
const newAnalysis = () => ({ grain_kind: "event", time_role: null, grouping_roles: [], required_partitions: [], measures: {} });

function ruleNotes(h, analysis) {
  if (!analysis) return null;
  return h("dl", null,
    h("dt", null, "适用粒度"), h("dd", null, grainLabels[analysis.grain_kind] || analysis.grain_kind),
    analysis.time_role ? [h("dt", { key: "t-label" }, "时间角色"), h("dd", { key: "t-value" }, analysis.time_role)] : null,
    h("dt", null, "可分组"), h("dd", null, analysis.grouping_roles.join("、") || "未登记"),
    h("dt", null, "保留分区"), h("dd", null, analysis.required_partitions.join("、") || "无"),
    ...Object.entries(analysis.measures).flatMap(([role, rule]) => [
      h("dt", { key: role + "-role" }, role),
      h("dd", { key: role + "-rule" }, methodLabels[rule.method] || rule.method,
        rule.method === "recompute_ratio" ? `：${rule.numerator_role} ÷ ${rule.denominator_role}` : ""),
    ]));
}

function analysisEditor(h, form, update) {
  const analysis = form.analysis;
  const roles = [...new Set(form.mappings.map(item => item.role.trim()).filter(Boolean))];
  const changes = patch => update("analysis", { ...analysis, ...patch });
  const roleOptions = roles.map(role => h("option", { key: role, value: role }, role));
  const listToggle = (key, role) => analysis[key].includes(role)
    ? analysis[key].filter(x => x !== role) : [...analysis[key], role];
  const patchRule = (role, rule) => {
    const measures = Object.fromEntries(Object.entries(analysis.measures).filter(([key]) => key !== role));
    changes({ measures: rule ? { ...measures, [role]: rule } : measures });
  };
  const currentMethods = analysis?.grain_kind === "snapshot"
    ? ["sum_at_as_of", "not_additive", "recompute_ratio"]
    : analysis?.grain_kind === "entity" ? ["not_additive", "recompute_ratio"]
      : ["sum_in_window", "distinct_in_window", "not_additive", "recompute_ratio"];
  return h("fieldset", null, h("legend", null, "分析约束"),
    h("label", null, h("input", { type: "checkbox", checked: Boolean(analysis),
      onChange: e => update("analysis", e.target.checked ? newAnalysis() : null) }), "登记结构化分析约束"),
    analysis ? h("div", null,
      h("p", null, "字段角色来自上方映射。汇总约束用于选择和复查，不会自动修改或执行 SQL。"),
      h("label", null, "行粒度类型", h("select", { value: analysis.grain_kind,
        onChange: e => changes({ grain_kind: e.target.value }) },
        Object.entries(grainLabels).map(([value, label]) => h("option", { key: value, value }, label)))),
      h("label", null, "时间字段角色", h("select", { value: analysis.time_role || "",
        required: analysis.grain_kind !== "entity",
        onChange: e => changes({ time_role: e.target.value || null }) },
        h("option", { value: "" }, "未选择"), roleOptions)),
      roles.map(role => {
        const grouped = analysis.grouping_roles.includes(role);
        const rule = Object.hasOwn(analysis.measures, role) ? analysis.measures[role] : null;
        return h("div", { key: role, className: "dbfox-data-knowledge__mapping" }, h("strong", null, role),
          h("label", null, h("input", { type: "checkbox", checked: grouped, "aria-label": "可分组 " + role,
            onChange: () => changes({ grouping_roles: listToggle("grouping_roles", role),
              required_partitions: grouped ? analysis.required_partitions.filter(x => x !== role) : analysis.required_partitions }) }), "可分组"),
          h("label", null, h("input", { type: "checkbox", checked: analysis.required_partitions.includes(role),
            disabled: !grouped, "aria-label": "必保留 " + role,
            onChange: () => changes({ required_partitions: listToggle("required_partitions", role) }) }), "必保留"),
          h("label", null, "汇总规则", h("select", { value: rule?.method || "", "aria-label": "汇总规则 " + role,
            onChange: e => patchRule(role, e.target.value ? { method: e.target.value } : null) },
            h("option", { value: "" }, "未定义"), rule && !currentMethods.includes(rule.method)
              ? h("option", { value: rule.method, disabled: true }, "请选择匹配当前粒度的规则") : null,
            currentMethods.map(method => h("option", { key: method, value: method }, methodLabels[method])))),
          rule?.method === "recompute_ratio" ? ["numerator_role", "denominator_role"].map((key, i) =>
            h("label", { key }, i === 0 ? "分子" : "分母", h("select", { required: true, value: rule[key] || "",
              onChange: e => patchRule(role, { ...rule, [key]: e.target.value }) },
              h("option", { value: "" }, "未选择"), roleOptions))) : null);
      })) : null);
}

function DomainPortfolio({ React, invoke, entities, onOpenAsset }) {
  const h = React.createElement;
  const [entity, setEntity] = React.useState("");
  const [requireContract, setRequireContract] = React.useState(false);
  const [result, setResult] = React.useState(null);
  const [loading, setLoading] = React.useState(false);
  const [error, setError] = React.useState("");
  const [reload, setReload] = React.useState(0);
  const [before, setBefore] = React.useState(null);
  React.useEffect(() => {
    let live = true;
    setLoading(true); setError(""); setResult(null);
    invoke("catalog.domain_portfolio", {
      entities: entity ? [entity] : [], require_contract: requireContract,
      ...(before == null ? {} : { before_sequence: before }),
    }).then(value => { if (live) setResult(value); })
      .catch(reason => { if (live) setError(reason instanceof Error ? reason.message : "读取项目口径失败。"); })
      .finally(() => { if (live) setLoading(false); });
    return () => { live = false; };
  }, [entity, requireContract, reload, before]);
  return h("section", { "aria-label": "项目已确认口径" },
    h("div", { className: "dbfox-data-knowledge__actions" },
      h("label", null, "筛选业务实体", h("select", { value: entity, onChange: e => {
        setBefore(null); setEntity(e.target.value);
      } }, h("option", { value: "" }, "全部实体"),
      Object.entries(entities).map(([id, description]) => h("option", { key: id, value: id }, description.aliases[0] || id)))),
      h("label", null, h("input", { type: "checkbox", checked: requireContract, onChange: e => {
        setBefore(null); setRequireContract(e.target.checked);
      } }), "仅有结构化分析约束"),
      h("button", { type: "button", onClick: () => { setBefore(null); setReload(v => v + 1); } }, "重新读取口径")),
    loading ? h("p", { role: "status" }, "正在读取项目口径…") : null,
    error ? h("p", { role: "alert" }, error) : null,
    result?.items.length === 0 ? h("p", null, "没有符合条件的当前口径。") : null,
    result?.items.map(item => h("article", { key: item.event.sequence },
      h("h4", null, item.event.term),
      h("small", null, `${item.database_label} · ${item.schema_name}.${item.table_name} · 修订 ${item.event.revision} · ${item.event.definition.source_id}`),
      h("p", null, item.event.definition.meaning),
      h("p", null, item.event.definition.applies_when),
      ruleNotes(h, item.event.definition.analysis),
      onOpenAsset ? h("button", { type: "button", onClick: () => onOpenAsset(item) }, "查看对应表") : null)),
    result?.next_before_sequence ? h("button", { type: "button",
      onClick: () => setBefore(result.next_before_sequence) }, "更早口径") : null,
    before != null ? h("button", { type: "button", onClick: () => setBefore(null) }, "回到第一页") : null);
}

export function CatalogKnowledgePanel({ React, host, projectId, databaseId, tableId, revision, columns, onOpenAsset }) {
  const h = React.createElement;
  React.useEffect(ensureStylesheet, []);
  const [reload, setReload] = React.useState(0);
  const [view, setView] = React.useState(null);
  const [form, setForm] = React.useState(null);
  const [error, setError] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [previous, setPrevious] = React.useState("");
  const [historyRevision, setHistoryRevision] = React.useState(null);
  const [share, setShare] = React.useState(false);
  const [showPortfolio, setShowPortfolio] = React.useState(false);
  const pending = React.useRef(false);
  const invoke = (operation, input) => host.operations.invoke(operation, input, { projectId });

  React.useEffect(() => {
    let current = true;
    setError("");
    setForm(null);
    setView(null);
    Promise.all([
      invoke("catalog.overview", { database_id: databaseId }),
      invoke("catalog.methods", {}),
    ]).then(async ([overview, pack]) => {
      if (revision !== overview.catalog_revision) throw new Error("目录已更新，请重新打开这张表。");
      const scope = { database_id: databaseId, resource_version: overview.resource_version,
        catalog_revision: revision, table_id: tableId };
      const history = await invoke("catalog.knowledge", historyRevision == null ? scope
        : { ...scope, previous_catalog_revision: historyRevision });
      if (current) setView({ scope, pack, history });
    }).catch(reason => {
      if (current) setError(reason instanceof Error ? reason.message : "读取项目知识失败。");
    });
    return () => { current = false; };
  }, [projectId, databaseId, tableId, revision, reload, historyRevision]);

  async function run(operation, payload, refresh = true) {
    if (pending.current) return;
    pending.current = true;
    setBusy(true);
    setError("");
    try {
      const result = await invoke(operation, payload);
      if (refresh) {
        setShare(false);
        setHistoryRevision(null);
        setReload(n => n + 1);
      }
      return result;
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "知识操作未完成，请核对目录与版本。");
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  const events = view?.history.events || [];
  const latest = new Map();
  for (const event of events) if (!latest.has(event.term)) latest.set(event.term, event);
  const update = (key, value) => setForm(previousForm => ({ ...previousForm, [key]: value }));
  const input = (label, key, options = {}) => h("label", { key },
    h("span", null, label), h("input", { ...options, value: form[key], onChange: e => update(key, e.target.value) }));
  function mapping(index, patch) {
    update("mappings", form.mappings.map((item, i) => i === index ? { ...item, ...patch } : item));
  }

  return h("section", { className: "dbfox-data-knowledge", "aria-label": "项目知识" },
    h("header", null, h("h3", null, "项目知识"),
      h("p", null, "登记这张表的业务口径。确认共享后，Agent 可在获得数据访问授权的对话中使用。它不是查询证据。")),
    error ? h("p", { role: "alert", className: "dbfox-data-table__status is-error" }, error) : null,
    !view ? (!error ? h("p", { role: "status" }, "正在读取…") :
      h("button", { type: "button", onClick: () => setReload(n => n + 1) }, "重试")) : null,
    view ? h(React.Fragment, null,
      h("div", { className: "dbfox-data-knowledge__actions", role: "group", "aria-label": "查看范围" },
        h("button", { type: "button", "aria-pressed": !showPortfolio, onClick: () => setShowPortfolio(false) }, "这张表"),
        h("button", { type: "button", "aria-pressed": showPortfolio, onClick: () => setShowPortfolio(true) }, "项目已确认口径")),
      showPortfolio ? h(DomainPortfolio, { React, invoke, entities: view.pack.dictionary.entities, onOpenAsset })
      : h(React.Fragment, null,
      h("div", { className: "dbfox-data-knowledge__actions" },
        h("button", { type: "button", disabled: busy || historyRevision != null, onClick: () => {
          setShare(false);
          setForm({ ...empty, entity: Object.keys(view.pack.dictionary.entities)[0] || "" });
        } }, "登记口径"),
        view.history.earlier_catalog_revisions?.length ? h("label", null, "历史目录版本",
          h("select", { value: previous, onChange: e => setPrevious(e.target.value) },
            h("option", { value: "" }, "选择版本"),
            view.history.earlier_catalog_revisions.map(item => h("option", { key: item, value: item }, item)))) : null,
        previous && +previous !== historyRevision ? h("button", { type: "button", disabled: busy,
          onClick: () => setHistoryRevision(+previous) }, "查看历史") : null,
        historyRevision != null ? h("button", { type: "button", disabled: busy,
          onClick: () => setHistoryRevision(null) }, "回到当前目录") : null
      ),
      h("div", null, events.length ? null : h("p", null, "此目录版本没有登记口径。"),
        [...latest.values()].map(event => h("article", { key: event.sequence },
          h("h4", null, event.term),
          h("small", null, `${states[event.status]}${event.active ? " · Agent 可用" : ""} · 修订 ${event.revision} · 来源 ${event.definition.source_id}`),
          h("p", null, event.definition.meaning),
          h("p", null, `${event.definition.grain} · ${event.definition.time_basis} · ${event.definition.unit}`),
          h("small", null, event.definition.applies_when),
          ruleNotes(h, event.definition.analysis),
          historyRevision != null ? (event.status === "confirmed" ? h("button", { type: "button", disabled: busy,
            onClick: () => void run("catalog.carry_forward", { ...view.scope, term: event.term,
              previous_catalog_revision: historyRevision, previous_revision: event.revision }) }, "带入当前目录为草稿") : null) :
            h("div", { className: "dbfox-data-knowledge__actions" },
              h("button", { type: "button", disabled: busy, onClick: () => {
                setShare(false);
                setForm({ ...toForm(event), revision: event.revision });
              } }, "修订"),
              event.status === "candidate" ? h(React.Fragment, null,
                h("label", null, h("input", { type: "checkbox", checked: share === event.sequence,
                  onChange: e => setShare(e.target.checked ? event.sequence : false) }), "允许 Agent 使用此口径"),
                h("button", { type: "button", disabled: busy || share !== event.sequence,
                  onClick: () => void run("catalog.review", { ...view.scope, term: event.term, action: "confirm",
                    expected_revision: event.revision, share_with_agent: true }) }, "确认共享")) : null,
              event.status !== "withdrawn" ? h("button", { type: "button", disabled: busy,
                onClick: () => void run("catalog.review", { ...view.scope, term: event.term, action: "withdraw",
                  expected_revision: event.revision }) }, "撤回") : null
            ),
          h("details", null, h("summary", null, "修订记录"),
            h("ul", null, events.filter(item => item.term === event.term).map(item => h("li", { key: item.sequence },
              `#${item.revision} ${states[item.status]} · ${item.recorded_at} · ${item.definition.meaning}`,
              item.carried_from_sequence ? ` · 承接记录 ${item.carried_from_sequence}` : ""))))
        )),
        view.history.next_before_sequence ? h("button", { type: "button", disabled: busy, onClick: async () => {
          const rest = await run("catalog.knowledge", { ...view.scope, before_sequence: view.history.next_before_sequence,
            ...(historyRevision == null ? {} : { previous_catalog_revision: historyRevision }) }, false);
          if (rest) setView(value => value === view ? { ...value, history: {
            ...rest, events: [...value.history.events, ...rest.events],
          } } : value);
        } }, "加载更早记录") : null),
      form ? h("form", { onSubmit: e => {
        e.preventDefault();
        if (!form.mappings.some(item => item.key) ||
            new Set(form.mappings.map(item => item.role.trim())).size !== form.mappings.length) {
          setError("请设置至少一个键字段，且每个业务角色只登记一次。");
          return;
        }
        void run("catalog.review", reviewPayload(view.scope, form, form.revision ?? 0));
      } },
        h("h4", null, form.revision == null ? "登记口径" : "修订口径"),
        input("业务名", "term", { required: true, maxLength: 64, readOnly: form.revision != null }),
        h("label", null, h("span", null, "实体"), h("select", { value: form.entity,
          onChange: e => update("entity", e.target.value) }, Object.entries(view.pack.dictionary.entities)
          .map(([id, value]) => h("option", { key: id, value: id }, value.aliases[0] || id)))),
        input("别名（逗号分隔）", "aliases", { maxLength: 240 }),
        ...[["粒度", "grain"], ["含义", "meaning"], ["时间口径", "time_basis"],
          ["适用条件", "applies_when"], ["单位", "unit"], ["来源编号", "source_id"]]
          .map(([label, key]) => input(label, key, { maxLength: ["unit", "source_id"].includes(key) ? 64 : 160, required: true })),
        input("失效日期（可选，UTC）", "expires_on", { type: "date" }),
        h("fieldset", null, h("legend", null, "字段映射"),
          form.mappings.map((item, index) => h("div", { key: index, className: "dbfox-data-knowledge__mapping" },
            h("label", null, "业务角色", h("input", { required: true, maxLength: 64, value: item.role,
              onChange: e => mapping(index, { role: e.target.value }) })),
            h("label", null, "实际字段", h("select", { required: true, value: item.column,
              onChange: e => mapping(index, { column: e.target.value }) },
              h("option", { value: "" }, "选择字段"), columns.map(c => h("option", { key: c.column_name }, c.column_name)))),
            h("label", null, "键字段", h("input", { type: "checkbox", checked: item.key,
              onChange: e => mapping(index, { key: e.target.checked }) })),
            h("button", { type: "button", onClick: () => update("mappings", form.mappings.filter((_, i) => i !== index)) }, "移除"))),
          h("button", { type: "button", disabled: form.mappings.length >= 10, onClick: () =>
            update("mappings", [...form.mappings, { role: "", column: "", key: false }]) }, "添加映射")),
        analysisEditor(h, form, update),
        h("div", { className: "dbfox-data-knowledge__actions" },
          h("button", { type: "submit", disabled: busy }, "保存草稿"),
          h("button", { type: "button", onClick: () => setForm(null) }, "取消"))
      ) : null
    )) : null);
}
