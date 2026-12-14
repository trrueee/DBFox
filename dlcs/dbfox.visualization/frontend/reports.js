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
    const validView = ({ selection, dimensions }) => (
      (!selection || (Number.isInteger(selection.column) && !!fields[selection.column]
        && Number.isInteger(selection.row) && !!rows[selection.row]))
      && (dimensions == null || (Array.isArray(dimensions) && dimensions.length > 0
        && dimensions.every(index => Number.isInteger(index) && !!fields[index])
        && new Set(dimensions).size === dimensions.length))
    );
    const presets = design.presets || [];
    const groups = result.filter_groups ?? (read.consistency === "durable_snapshot" ? null : fields.map(field => {
      const first = new Map();
      return field.values.map((value, i) => {
        if (!first.has(value)) first.set(value, i);
        return first.get(value);
      });
    }));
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
      || !validView(design) || !Array.isArray(presets) || presets.length > 6
      || presets.some(p => !/^[a-f0-9]{32}$/.test(p.id) || typeof p.name !== "string" || !validView(p))
      || new Set(presets.map(p => p.id)).size !== presets.length
      || (design.comparison && !presets.some(p => p.id === design.comparison))
      || (read.consistency !== "durable_snapshot" && (presets.length || design.dimensions || design.comparison))
      || !Array.isArray(groups) || groups.length !== fields.length
      || groups.some(vector => !Array.isArray(vector) || vector.length !== rows.length
        || vector.some((tag, i) => !Number.isInteger(tag) || tag < 0 || tag > i || vector[tag] !== tag))) {
      throw new Error("Unavailable report");
    }
    return { ...result, rows, fields, blocks, groups };
  }

  function Body({ original, note, rows, context, change, dimensions }) {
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
    if (block.kind === "table") {
      block = { ...block, fields: dimensions || block.fields,
        ...(rows.length > block.limit ? { description: "仅展示前 " + block.limit + " 行；指标按筛选后的全部行计算。" } : {}) };
    }
    return h(Block, { block, rows: visible, surface: "workspace", insight: label(block), onToast: context.onToast });
  }

  function Editor({ data, artifact, context, request }) {
    const [draft, setDraft] = React.useState(data.design);
    const [column, setColumn] = React.useState(data.design.selection?.column ?? 0);
    const [presetName, setPresetName] = React.useState("");
    const [presetId, setPresetId] = React.useState("");
    const { fields, rows, blocks, revision, head, read, groups } = data;
    const { parts, selection } = draft;
    const presets = draft.presets || [];
    const selectedPreset = presets.find(p => p.id === presetId);
    const compared = presets.find(p => p.id === draft.comparison);
    const durable = read.consistency === "durable_snapshot";
    const matchingRows = (filter) => {
      if (!filter) return rows;
      const values = groups[filter.column];
      return rows.filter((_, row) => values[row] === values[filter.row]);
    };
    const filtered = matchingRows(selection);
    const labelChoices = groups[column].flatMap((first, i) => first === i ? [i] : []);
    const labels = labelChoices.map(i => {
      const val = fields[column].values[i];
      return val == null ? "（空值）" : JSON.stringify(val);
    });
    const duplicateLabel = (text) => labels.indexOf(text) !== labels.lastIndexOf(text);
    const fieldsFor = (dims) => dims ? dims.map(i => fields[i].name) : undefined;
    const available = data.catalog.filter((b) => !parts.includes(b.id));
    const update = (values) => setDraft((s) => ({ ...s, ...values }));
    const dirty = JSON.stringify(draft) !== JSON.stringify(data.design);
    const applyPreset = (p) => {
      setColumn(p.selection?.column ?? 0);
      update({ selection: p.selection, dimensions: p.dimensions });
    };
    const normalizedName = presetName.trim();
    const canAdd = normalizedName && presets.length < 6
      && !presets.some(p => p.name.toLocaleLowerCase() === normalizedName.toLocaleLowerCase());
    const savePreset = () => {
      if (!canAdd) return;
      const next = { name: normalizedName, id: crypto.randomUUID().replaceAll("-", ""),
        selection: draft.selection || null, dimensions: draft.dimensions || null };
      update({ presets: [...presets, next] });
      setPresetId(next.id);
      setPresetName("");
    };
    const dimensions = draft.dimensions || fields.map((_, i) => i);
    const dimensionToggle = (index) => {
      const next = dimensions.includes(index) ? dimensions.filter(i => i !== index) : [...dimensions, index];
      if (next.length) update({ dimensions: next });
    };
    const comparisonPanel = (name, selectedRows, dims) => h("section", { className: "dbfox-compose__comparison-column", "aria-label": name },
      h("h4", null, name), h("p", null, selectedRows.length + " / " + rows.length + " 行"),
      parts.filter(id => blocks.get(id).kind !== "text").map(id => h(Body, {
        key: id, original: blocks.get(id), rows: selectedRows, context, dimensions: fieldsFor(dims),
      })));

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
    const renderParts = (columns) => h("div", { className: "dbfox-visualization__grid dbfox-visualization__grid--columns-" + columns },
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
            h(Body, { original: b, rows: filtered, note: draft.note, context, change: update, dimensions: fieldsFor(draft.dimensions) }));
        }));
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
          setPresetId("");
          setPresetName("");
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
        } }, option("", "全部"), labelChoices.map((i, at) => option(i,
          labels[at] + (duplicateLabel(labels[at]) ? " · 来源行 " + (i + 1) : "")))),
        h("span", { role: "status" }, filtered.length + " / " + rows.length + " 行" +
          (dirty ? " · 未保存" : revision ? " · v" + revision : " · 草稿")),
        h("select", { "aria-label": "布局", value: draft.columns,
          onChange: (e) => update({ columns: Number(e.target.value) }) }, option(1, "单列"), option(2, "双列")),
        h("select", { "aria-label": "添加组件", value: "", disabled: !available.length || parts.length >= 10,
          onChange: (e) => { if (e.target.value) update({ parts: [...parts, e.target.value] }); } },
        option("", "＋ 添加组件"), available.map((b) => option(b.id, label(b))))),
      h("p", { className: "dbfox-compose__coverage" }, durable
        ? "数据范围：此查询快照的全部 " + rows.length + " 行，不代表源库全部。指标和比较覆盖筛选后的匹配行；明细表最多显示 100 行。"
        : "数据范围：本次实时只读重查的完整小型结果。命名视图和对比仅适用于耐久快照。"),
      durable ? h("details", { className: "dbfox-compose__presets" },
        h("summary", null, "维度与视图预设" + (presets.length ? " · " + presets.length + " 个" : "")),
        h("p", null, "选择明细维度并记录当前筛选。预设随报告版本保存，不复制数据或新增证据。"),
        h("fieldset", { className: "dbfox-compose__line" }, h("legend", null, "明细维度（按选择顺序）"),
          fields.map((field, i) => h("label", { key: field.name },
            h("input", { type: "checkbox", checked: dimensions.includes(i),
              disabled: dimensions.length === 1 && dimensions[0] === i,
              onChange: () => dimensionToggle(i) }), " " + field.name)),
          button("恢复全部维度", () => update({ dimensions: null }), draft.dimensions == null)),
        h("div", { className: "dbfox-compose__line" },
          h("input", { value: presetName, maxLength: 40, "aria-label": "预设名称", placeholder: "例如：重点门店",
            onChange: e => setPresetName(e.target.value) }),
          button("记录当前视图", savePreset, !canAdd),
          h("select", { "aria-label": "选择已有预设", value: selectedPreset?.id || "",
            onChange: e => setPresetId(e.target.value) },
          option("", "选取预设"), presets.map(p => option(p.id, p.name))),
          button("应用预设", () => applyPreset(selectedPreset), !selectedPreset),
          button("更新此预设", () => update({ presets: presets.map(p => p.id === presetId
            ? { ...p, selection: draft.selection || null, dimensions: draft.dimensions || null } : p) }), !selectedPreset),
          button("删除此预设", () => {
            update({ presets: presets.filter(p => p.id !== presetId),
              comparison: draft.comparison === presetId ? null : draft.comparison });
            setPresetId("");
          }, !selectedPreset)),
        h("label", null, "并列比较 ", h("select", { "aria-label": "选择对比预设", value: compared?.id || "",
          onChange: e => update({ comparison: e.target.value || null }) },
        option("", "关闭比较"), presets.map(p => option(p.id, p.name))))) : null,
      compared ? h("section", { className: "dbfox-compose__compare", "aria-label": "同源视图比较" },
        h("h3", null, "同一快照的视图比较"),
        h("p", null, "两侧分别应用各自的筛选与明细维度；行数可能重叠，不应相加。"),
        h("div", { className: "dbfox-visualization__grid dbfox-visualization__grid--columns-2" },
          h("section", { className: "dbfox-compose__comparison-column", "aria-label": "当前视图" },
            h("h4", null, "当前视图"), h("p", null, filtered.length + " / " + rows.length + " 行"), renderParts(1)),
          comparisonPanel(compared.name, matchingRows(compared.selection), compared.dimensions))) : renderParts(draft.columns),
      blocked ? h("p", { role: "alert" }, "请填写名称和已添加的备注，至少保留一项指标或图表。") : null,
      !blocked && head >= 100 ? h("p", { role: "status" }, "已满 100 版，仍可查看历史。") : null,
      h("details", { className: "dbfox-compose__source" },
        h("summary", null, receipt + " · " + artifact.title + " · 核对来源"),
        h("p", null, "本次读取 " + read.read_at + " · " + read.read_id),
        revision ? h("p", null, "保存于 " + data.saved_at + " · " + data.saved_read_id +
          (data.based_on ? " · 基于 v" + data.based_on : "")) : null,
        h("p", null, "结果 " + artifact.id + " · v" + artifact.version + " · Run " + data.run_id),
        h("p", null, "资源版本 " + read.source_version + " · 查询指纹 " + read.source_fingerprint),
        h("p", null, "报告 " + data.report_id + " · 绑定 " + data.binding),
        h("p", null, "保存记录只包含布局、备注、筛选位置、维度和来源标识。实时结果在打开、换版和保存时重新查询；值或行序变化需从新结果另建。")));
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
      state.status === "uncertain" ? h("p", { role: "alert" }, "未确认保存结果。为避免展示过期数据，已收起视图；重新核对后可查看当前保存版本。")
        : state.status === "unavailable" ? h("p", { role: "alert" }, "原来源不可用、版本已变化或已超出完整读取范围。未展示旧数据，也未自动改绑其他快照。") : null,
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
