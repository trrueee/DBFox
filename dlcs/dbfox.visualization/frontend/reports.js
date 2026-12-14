// The server owns the available blocks and the revision graph. This projection
// holds only an unsaved selection; all reads/saves require a fresh host check.
export function registerReports(host, React, Block, decodeRows) {
  const h = React.createElement;
  const label = (b) => b.label || b.title || b.id;
  const option = (value, text) => h("option", { key: value, value }, text);
  const button = (title, onClick, disabled, text = title) => h("button", {
    type: "button", onClick, disabled, title, "aria-label": title,
  }, text);
  const types = ["metric", "chart", "table", "text"];

  function decode(result, target) {
    const { read, catalog, design } = result;
    const rows = decodeRows(read);
    const fields = read.payload.fields;
    const selected = design.selection;
    const blocks = new Map(catalog.map((b) => [b.id, b]));
    if (result.artifact_id !== target.id || result.artifact_version !== target.version
      || result.session_id !== target.session_id || !result.project_id
      || !["live_reexecution", "durable_snapshot"].includes(read.consistency)
      || read.payload.has_next_page || read.payload.source_truncated || !rows.length
      || rows.length !== read.payload.row_count || rows.length > 500
      || !Number.isInteger(result.revision) || result.revision > result.head
      || !/^[a-f0-9]{64}$/.test(result.binding) || !/^[a-f0-9]{64}$/.test(result.report_id)
      || !catalog.every((b) => types.includes(b.kind))
      || !design.parts.every((key) => blocks.has(key))
      || (selected && (!fields[selected.column] || !rows[selected.row]))) {
      throw new Error("Unavailable report");
    }
    return { ...result, rows, fields, blocks };
  }

  function Body({ original, note, rows, context, change }) {
    let block = original;
    let visible = rows;
    if (block.kind === "text") {
      return h("label", { className: "dbfox-compose__note" }, "用户备注", h("textarea", {
        value: note, maxLength: 500, rows: 3, placeholder: "添加解释或复核意见",
        onChange: (e) => change({ note: e.target.value }),
      }));
    }
    if (block.kind === "metric" && block.aggregation === "sum") {
      const values = rows.map((r) => r[block.field]).filter((v) => v != null);
      const sum = values.length ? values.reduce((total, v) => total + BigInt(v), 0n) : null;
      // No Number conversion, including for currency stored in integer minor units.
      block = { ...block, field: null, aggregation: null, value: sum?.toLocaleString("zh-CN"), format: "text" };
    }
    if (block.kind === "chart") {
      const y = block.spec.encoding.y.field;
      // Preserve nominal labels such as "0007". Never mutate the shared table.
      visible = rows.map((r) => ({ ...r, [y]: r[y] == null ? null : Number(r[y]) }));
      block = { ...block, minHeight: block.min_height };
    }
    if (block.kind === "table" && rows.length > block.limit) {
      block = { ...block, description: "仅展示前 " + block.limit + " 行；指标按筛选后的全部行计算。" };
    }
    return h(Block, { block, rows: visible, surface: "workspace", insight: label(block), onToast: context.onToast });
  }

  function Editor({ data, artifact, context, request }) {
    const [draft, setDraft] = React.useState(data.design);
    const [column, setColumn] = React.useState(data.design.selection?.column ?? 0);
    const { fields, rows, blocks, revision, head, read } = data;
    const { parts, selection } = draft;
    const current = selection && fields[selection.column];
    const filtered = React.useMemo(() => current
      ? rows.filter((r) => r[current.name] === current.values[selection.row])
      : rows, [rows, current, selection]);
    const choices = new Map();
    fields[column].values.forEach((v, i) => { if (!choices.has(v)) choices.set(v, i); });
    const available = data.catalog.filter((b) => !parts.includes(b.id));
    const update = (values) => setDraft((s) => ({ ...s, ...values }));
    const dirty = JSON.stringify(draft) !== JSON.stringify(data.design);
    const blocked = !draft.title.trim() || !parts.some((key) => ["metric", "chart"].includes(blocks.get(key).kind))
      || (parts.includes("note") && !draft.note.trim());
    const history = revision < head;
    const save = () => request("save", {
      design: draft, expected_head: head, based_on: revision,
      command_id: crypto.randomUUID().replaceAll("-", ""), binding: data.binding,
    }, data);
    const reorder = (at, delta) => {
      const next = [...parts];
      [next[at], next[at + delta]] = [next[at + delta], next[at]];
      update({ parts: next });
    };
    const receipt = read.consistency === "durable_snapshot" ? "快照" : "实时重查";
    return h("section", { className: "dbfox-visualization dbfox-visualization--workspace dbfox-compose" },
      h("header", { className: "dbfox-compose__line" },
        h("input", {
          className: "dbfox-compose__title", "aria-label": "报告名称", maxLength: 96, value: draft.title,
          onChange: (e) => update({ title: e.target.value }),
        }),
        head > 0 ? h("select", {
          "aria-label": "查看报告版本", value: revision, disabled: dirty,
          onChange: (e) => request("open", { revision: Number(e.target.value) }, data),
        }, Array.from({ length: head }, (_, i) => option(head - i, "v" + (head - i) + (i ? "" : " · 最新")))) : null,
        dirty ? button("放弃修改", () => {
          setDraft(data.design);
          setColumn(data.design.selection?.column ?? 0);
        }) : null,
        button(history && !dirty ? "恢复为新版" : head ? "保存为新版" : "保存报告", save,
          blocked || head >= 100 || (head > 0 && !dirty && !history))),
      h("div", { className: "dbfox-compose__line" },
        h("select", { "aria-label": "筛选字段", value: column, onChange: (e) => {
          setColumn(Number(e.target.value));
          update({ selection: null });
        } }, fields.map((f, i) => option(i, f.name))),
        h("select", { "aria-label": "筛选值", value: selection?.row ?? "", onChange: (e) => {
          update({ selection: e.target.value === "" ? null : { column, row: Number(e.target.value) } });
        } }, option("", "全部"), [...choices].map(([v, i]) => option(i, v == null ? "（空值）" : JSON.stringify(v)))),
        h("span", { role: "status" }, filtered.length + " / " + rows.length + " 行" +
          (dirty ? " · 未保存" : revision ? " · v" + revision : " · 草稿")),
        h("select", { "aria-label": "布局", value: draft.columns,
          onChange: (e) => update({ columns: Number(e.target.value) }) }, option(1, "单列"), option(2, "双列")),
        h("select", { "aria-label": "添加组件", value: "", disabled: !available.length || parts.length >= 10,
          onChange: (e) => { if (e.target.value) update({ parts: [...parts, e.target.value] }); } },
        option("", "＋ 添加组件"), available.map((b) => option(b.id, label(b))))),
      blocked ? h("p", { role: "alert" }, "请填写名称和已添加的备注，至少保留一项指标或图表。") : null,
      !blocked && head >= 100 ? h("p", { role: "status" }, "已满 100 版，仍可查看历史。") : null,
      h("div", { className: "dbfox-visualization__grid dbfox-visualization__grid--columns-" + draft.columns },
        parts.map((id, index) => {
          const b = blocks.get(id);
          const name = label(b);
          return h("section", { key: id, className: "dbfox-compose__part", "aria-label": name },
            h("div", { className: "dbfox-compose__tools" },
              button("前移 " + name, () => reorder(index, -1), index === 0, "↑"),
              button("后移 " + name, () => reorder(index, 1), index === parts.length - 1, "↓"),
              button("移除 " + name, () => update({
                parts: parts.filter((key) => key !== id), note: id === "note" ? "" : draft.note,
              }), false, "×")),
            h(Body, { original: b, rows: filtered, note: draft.note, context, change: update }));
        })),
      h("details", { className: "dbfox-compose__source" },
        h("summary", null, receipt + " · " + artifact.title + " · 核对来源"),
        h("p", null, "本次读取 " + read.read_at + " · " + read.read_id),
        revision ? h("p", null, "保存于 " + data.saved_at + " · " + data.saved_read_id +
          (data.based_on ? " · 基于 v" + data.based_on : "")) : null,
        h("p", null, "结果 " + artifact.id + " · v" + artifact.version + " · Run " + data.run_id),
        h("p", null, "资源版本 " + read.source_version + " · 查询指纹 " + read.source_fingerprint),
        h("p", null, "报告 " + data.report_id + " · 绑定 " + data.binding),
        h("p", null, "保存记录只包含组合方式、备注、筛选和来源标识。实时结果在打开、换版和保存时重新查询；值或行序变化需从新结果另建。")));
  }

  function Report({ artifact, context }) {
    const [state, setState] = React.useState({ status: "idle" });
    const pending = React.useRef(null);
    React.useEffect(() => {
      const stop = () => {
        pending.current?.abort();
        pending.current = null;
      };
      const hide = () => {
        if (document.hidden) {
          stop();
          setState({ status: "idle" });
        }
      };
      document.addEventListener("visibilitychange", hide);
      return () => { stop(); document.removeEventListener("visibilitychange", hide); };
    }, []);
    async function request(action, values = {}, previous = null) {
      if (pending.current || !artifact.session_id) return;
      const controller = new AbortController();
      pending.current = controller;
      setState({ status: "loading" });
      try {
        const result = await host.operations.invoke("report." + action, {
          artifact_id: artifact.id, artifact_version: artifact.version, ...values,
        }, { sessionId: artifact.session_id, projectId: previous?.project_id, signal: controller.signal });
        if (controller.signal.aborted) return;
        const data = decode(result, artifact);
        if ((previous && (previous.report_id !== data.report_id || previous.binding !== data.binding))
            || (action === "save" && data.revision !== values.expected_head + 1)
            || (values.revision != null && values.revision !== data.revision)) throw new Error("Revision changed");
        setState({ status: "ready", data });
      } catch {
        if (!controller.signal.aborted) setState({ status: action === "save" ? "uncertain" : "unavailable" });
      } finally {
        if (pending.current === controller) pending.current = null;
      }
    }
    if (state.status === "ready") return h(Editor, { artifact, context, request, data: state.data });
    if (state.status === "loading") return h("p", { role: "status" }, "核对会话与结果版本…");
    const live = artifact.type === "dbfox.data.result_view";
    return h("section", { className: "dbfox-visualization dbfox-visualization--workspace dbfox-compose" },
      h("header", { className: "dbfox-visualization__heading" },
        h("h3", null, "组合报告"),
        h("p", null, "把当前结果组合成指标、图表和明细，按版本保存。限完整的 1–500 行、1–12 列小型结果。"),
        h("p", null, live ? "打开、切换版本和保存时会只读重查；不覆盖旧报告，也不保存结果行。" : "每次打开、换版和保存都会重新核对原快照。")),
      state.status === "uncertain" ? h("p", { role: "alert" }, "未确认保存结果，请重新读取最新版本。")
        : state.status === "unavailable" ? h("p", { role: "alert" }, "无法核对权限、版本或完整数据，请检查原表或重新生成结果。") : null,
      h("div", { className: "dbfox-compose__line" },
        button(live ? "只读重查并打开" : "核对快照并打开", () => request("open"), !artifact.session_id)));
  }

  host.artifactViews.register({
    id: "dbfox.visualization.compose", title: "组合报告", priority: 60,
    surfaces: ["workspace"],
    artifactTypes: [
      { type: "dbfox.data.result_view", schemaVersions: [2] },
      { type: "dbfox.data.snapshot", schemaVersions: [2] },
    ],
    representationTypes: ["dbfox.dataframe.v1"],
    requiredOperation: { representationType: "dbfox.dataframe.v1", name: "page", resultKind: "json" },
    parsePayload: (value) => value,
    render: (artifact, _payload, context) => h(Report, {
      key: [artifact.id, artifact.version, artifact.session_id].join(":"), artifact, context,
    }),
  });
}
