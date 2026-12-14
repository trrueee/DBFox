// This view is a presentation of a host-authorized Result, never a new query.
// Its only writable fields are two inclusive local dates and one measure id.
export function registerPublishedWindow(host, React, ResultGrid) {
  const h = React.createElement;
  const representation = "dbfox.dataframe.v1";
  const operation = "published.window";
  const sha = /^[a-f0-9]{64}$/;
  const same = (x, y) => x.start === y.start && x.end === y.end && x.measure === y.measure;
  const valid = ({ dates, binding }, choice) => dates.includes(choice.start)
    && dates.includes(choice.end) && choice.start <= choice.end
    && binding.measures.some((m) => m.field === choice.measure);

  function readResult(result, artifact) {
    const data = result.payload;
    const b = data.binding;
    const reject = () => { throw new Error("Unsupported published window"); };
    if (result.representation_type !== representation || result.operation !== operation
      || result.representation_version !== 1 || result.consistency !== "live_reexecution"
      || b.format !== "published_calendar_v1" || !sha.test(data.binding_sha256)
      || !artifact.session_id || artifact.session_id !== b.session_id
      || artifact.id !== b.artifact_id || data.artifact_id !== artifact.id
      || artifact.version !== b.artifact_version || !b.project_id
      || b.resource_version !== result.source_version || b.query_fingerprint !== result.source_fingerprint
      || artifact.resource_refs?.length !== 1 || artifact.resource_refs[0].id !== b.database_id
      || artifact.resource_refs[0].kind !== "dbfox.data.database"
      || artifact.resource_refs[0].version !== b.resource_version
      || artifact.payload?.queryFingerprint !== b.query_fingerprint
      || artifact.payload?.sourceSqlArtifactId !== b.sql_artifact_id
      || !Number.isSafeInteger(data.revision) || data.revision < 0
      || data.has_next_page !== false || data.source_truncated !== false
      || !Number.isInteger(data.row_count) || data.row_count < 1 || data.row_count > 366
      || !sha.test(b.projection_sha256) || !sha.test(b.rows_sha256) || !sha.test(b.model_sha256)
      || !Object.keys(b.inputs).length || Object.values(b.inputs).some((v) => !sha.test(v))
      || !b.measures.length || b.measures.length > 6
      || new Set([b.day_field, ...b.measures.map((m) => m.field)]).size !== b.measures.length + 1) reject();
    const field = (name) => {
      const found = data.fields.filter((f) => f.name === name);
      if (found.length !== 1 || found[0].values.length !== data.row_count) reject();
      return found[0].values;
    };
    const dates = field(b.day_field);
    const first = Date.parse(b.start + "T00:00:00Z");
    if (dates.at(-1) !== b.end || dates.some((s, i) => (
      s !== new Date(first + i * 86400000).toISOString().slice(0, 10)
    ))) reject();
    const values = new Map(b.measures.map((m) => [m.field, field(m.field).map((value) => {
      if (typeof value !== "string" || !/^-?\d{1,20}$/.test(value)) reject();
      return BigInt(value);
    })]));
    const model = { binding: b, hash: data.binding_sha256, dates, values,
      selection: data.selection, revision: data.revision };
    if (!valid(model, model.selection)) reject();
    return model;
  }

  function Source({ binding: b, hash }) {
    const items = [
      ["数据资产", b.asset], ["项目", b.project_id], ["数据库", b.database_id],
      ["发布作业", b.job_id], ...Object.entries(b.inputs).map(([name, version]) => ["输入 · " + name, version]),
      ["模型 SHA-256", b.model_sha256], ["投影 SHA-256", b.projection_sha256],
      ["来源 SQL", b.sql_artifact_id], ["查询指纹", b.query_fingerprint],
      ["结果", b.artifact_id + " · v" + b.artifact_version],
      ["结果摘要", b.rows_sha256], ["绑定摘要", hash],
    ];
    return h("details", null,
      h("summary", null, "SQLite 投影 · 实时重查 · 资源 " + b.resource_version + " · " + b.projection_sha256.slice(0, 12)),
      h("dl", null, items.map(([key, value]) => h(React.Fragment, { key },
        h("dt", null, key), h("dd", null, value)))));
  }

  function PublishedWindow({ artifact, access }) {
    const [model, setModel] = React.useState(null);
    const [choice, setChoice] = React.useState(null);
    const [status, setStatus] = React.useState("loading");
    const [reload, setReload] = React.useState(0);
    const write = React.useRef(null);
    const { id, session_id: sessionId, version } = artifact;
    React.useEffect(() => {
      const reader = new AbortController();
      setStatus("loading");
      setModel(null);
      setChoice(null);
      async function load() {
        try {
          if (!sessionId) throw new Error("Missing session");
          const result = await access.read(id, representation, { operation, parameters: {} }, reader.signal);
          if (reader.signal.aborted) return;
          const next = readResult(result, artifact);
          setChoice(next.selection);
          setModel(next);
          setStatus("ready");
        } catch {
          if (!reader.signal.aborted) setStatus("unavailable");
        }
      }
      void load();
      return () => {
        reader.abort();
        write.current?.abort();
        write.current = null;
      };
    }, [id, sessionId, version, access, reload]);

    if (status === "unavailable" || status === "conflict") {
      return h("section", { className: "dbfox-data-window", role: "alert" },
        h("p", null, status === "conflict"
          ? "保存未确认。重新读取已保存的视图后再修改。"
          : "无法核对当前数据版本或访问权限。"),
        h("button", { type: "button", onClick: () => setReload((n) => n + 1) }, "重新读取"));
    }
    if (!model || !choice) return h("p", { role: "status" }, "正在核对发布版本…");
    const { binding: b, dates, values, revision, hash } = model;
    const canCompute = valid(model, choice);
    const saving = status === "saving";
    const changed = !same(model.selection, choice);
    const measure = b.measures.find((m) => m.field === choice.measure);
    const rows = [];
    let total = 0n;
    if (canCompute) {
      const label = measure.label + "（" + b.unit + "）";
      dates.forEach((day, i) => {
        if (day >= choice.start && day <= choice.end) {
          const value = values.get(choice.measure)[i];
          total += value;
          rows.push({ 日期: day, [label]: value });
        }
      });
    }
    async function save() {
      if (write.current || !canCompute || !changed) return;
      const writer = new AbortController();
      write.current = writer;
      setStatus("saving");
      try {
        const saved = await host.operations.invoke("published.save", {
          artifact_id: id, binding_sha256: hash, revision, selection: choice,
        }, { projectId: b.project_id, sessionId, signal: writer.signal });
        if (writer.signal.aborted) return;
        if (saved.artifact_id !== id || saved.binding_sha256 !== hash
          || saved.revision !== revision + 1 || !same(saved.selection, choice)) {
          throw new Error("Mismatched response");
        }
        setModel({ ...model, revision: saved.revision, selection: saved.selection });
        setStatus("ready");
      } catch {
        if (!writer.signal.aborted) {
          setModel(null);
          setChoice(null);
          setStatus("conflict");
        }
      } finally {
        if (write.current === writer) write.current = null;
      }
    }
    const update = (field) => (e) => setChoice({ ...choice, [field]: e.target.value });
    const calendar = (key, title) => h("label", null, title, h("input", {
      type: "date", min: b.start, max: b.end, disabled: saving,
      value: choice[key], onChange: update(key), "aria-invalid": !canCompute,
    }));
    return h("section", { className: "dbfox-data-window", "aria-label": "日期视图" },
      h("div", { className: "dbfox-data-window__filters" },
        calendar("start", "开始日期"), calendar("end", "结束日期"),
        h("label", null, "指标", h("select", {
          value: choice.measure, disabled: saving, onChange: update("measure"),
        }, b.measures.map((m) => h("option", { key: m.field, value: m.field }, m.label)))),
        h("button", { type: "button", disabled: saving || !canCompute || !changed, onClick: save }, "保存视图")),
      h("small", { role: "status" }, "UTC" + b.offset + " · 含首尾日期 · " +
        (saving ? "保存中…" : changed ? "未保存" : revision ? "已保存 · v" + revision : "初始视图")),
      canCompute ? h(React.Fragment, null,
        h("div", { className: "dbfox-data-window__metric" },
          h("span", null, measure.label + " · " + rows.length + " 天"),
          h("output", { "aria-label": "合计" }, total.toLocaleString("zh-CN") + " " + b.unit),
          h("p", null, measure.meaning)),
        h(ResultGrid, { key: [choice.measure, choice.start, choice.end].join(":"), rows, columns: Object.keys(rows[0]) }))
        : h("p", { role: "alert" }, "请选择 " + b.start + " 至 " + b.end + " 内的有效日期区间。"),
      h(Source, { binding: b, hash }));
  }

  host.artifactViews.register({
    id: "dbfox.data.published-window", title: "日期视图", priority: 75,
    surfaces: ["workspace"],
    artifactTypes: [{ type: "dbfox.data.result_view", schemaVersions: [2] }],
    representationTypes: [representation],
    requiredOperation: { representationType: representation, name: operation, resultKind: "json" },
    parsePayload: (value) => value,
    render: (artifact, _payload, context) => h(PublishedWindow, {
      key: [artifact.id, artifact.version, artifact.session_id].join(":"),
      artifact, access: context.representations,
    }),
  });
}
