// Session-scoped analyst workspace. All authority and query execution stay in Data.
const VIEW = "dbfox.data.compute";
const ref = ({ database_id, resource_version }) => ({ database_id, resource_version });

export function registerComputeWorkbench(host, React) {
  const h = React.createElement;

  function ComputeWorkbench({ projectId, sessionId, workbenchScopeId, onAsk }) {
    const [catalog, setCatalog] = React.useState(null);
    const [search, setSearch] = React.useState("");
    const [query, setQuery] = React.useState({ search: "", offset: 0 });
    const [inputs, setInputs] = React.useState([]);
    const [program, setProgram] = React.useState("");
    const [sourceId, setSourceId] = React.useState("");
    const [captureSql, setCaptureSql] = React.useState("");
    const [description, setDescription] = React.useState(null);
    const [plans, setPlans] = React.useState([]);
    const [planOpen, setPlanOpen] = React.useState(null);
    const [planTitle, setPlanTitle] = React.useState("");
    const [planNext, setPlanNext] = React.useState(null);
    const [receipt, setReceipt] = React.useState(null);
    const [status, setStatus] = React.useState("");
    const [busy, setBusy] = React.useState(false);
    const [revision, setRevision] = React.useState(0);
    const [python, setPython] = React.useState("");
    const [packet, setPacket] = React.useState(null);
    const [output, setOutput] = React.useState(null);
    const [consent, setConsent] = React.useState(false);
    const [imported, setImported] = React.useState(null);
    const outputEpoch = React.useRef(0);
    const current = React.useRef(null);
    const options = { projectId, sessionId };
    React.useEffect(() => () => current.current?.abort(), []);

    React.useEffect(() => {
      const request = new AbortController();
      host.operations.invoke("datasets.list", query, { projectId, sessionId, signal: request.signal })
        .then((data) => { if (!request.signal.aborted) setCatalog(data); })
        .catch(() => {
          if (!request.signal.aborted) { setCatalog(null); setStatus("无法读取当前会话的数据集。"); }
        });
      return () => request.abort();
    }, [projectId, sessionId, query, revision]);

    async function action(name, input, complete) {
      if (current.current) return;
      const request = new AbortController();
      current.current = request;
      setBusy(true);
      setStatus("");
      try {
        const result = await host.operations.invoke(name, input, { ...options, signal: request.signal });
        if (!request.signal.aborted) complete(result);
      } catch {
        if (!request.signal.aborted) setStatus("操作未完成。请核对数据集版本、会话、字段和只读 SQL。");
      } finally {
        if (current.current === request) {
          current.current = null;
          if (!request.signal.aborted) setBusy(false);
        }
      }
    }

    function select(item) {
      setInputs((prior) => {
        if (prior.some((value) => value.database_id === item.database_id)) {
          return prior.filter((value) => value.database_id !== item.database_id);
        }
        if (prior.length >= 4) return prior;
        const alias = [1, 2, 3, 4].map((n) => "input_" + n)
          .find((name) => !prior.some((value) => value.alias === name));
        return [...prior, { ...ref(item), name: item.name, alias }];
      });
    }

    function finish(result) {
      if (result.project_id !== projectId || result.session_id !== sessionId) {
        setStatus("计算结果不属于当前会话。");
        return;
      }
      setReceipt(result);
      setRevision((value) => value + 1);
    }

    const openReceipt = () => {
      if (!receipt || !host.workbench?.openArtifact || current.current) return;
      const request = new AbortController();
      current.current = request;
      setBusy(true);
      host.workbench.openArtifact({
        projectId, sessionId, runId: receipt.run_id, artifactId: receipt.snapshot_artifact_id,
      }, { workbenchScopeId, signal: request.signal }).catch(() => {
        if (!request.signal.aborted) setStatus("无法打开结果，可能已切换工作区或撤销访问。");
      }).finally(() => {
        if (current.current === request) {
          current.current = null;
          if (!request.signal.aborted) setBusy(false);
        }
      });
    };

    const chosen = catalog?.capture_sources.find((source) => source.database_id === sourceId);
    const names = inputs.map((item) => item.alias);
    const canCompute = inputs.length >= 2 && new Set(names).size === names.length
      && names.every((name) => /^[a-z][a-z0-9_]{0,31}$/.test(name) && name !== "data") && program.trim().length > 0;
    const visibleItems = catalog?.datasets ?? [];
    const canExport = inputs.length > 0 && new Set(names).size === names.length
      && names.every((name) => /^[a-z][a-z0-9_]{0,31}$/.test(name)) && python.trim().length > 0;

    function downloadPacket() {
      const url = URL.createObjectURL(new Blob([packet.document], { type: "application/json" }));
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = packet.exchange_id + ".json";
      anchor.click();
      setTimeout(() => URL.revokeObjectURL(url), 0);
    }

    function clearPacket() {
      outputEpoch.current += 1;
      setPacket(null); setOutput(null); setConsent(false);
    }

    async function readOutput(file) {
      const epoch = ++outputEpoch.current;
      setOutput(null); setConsent(false);
      if (!file || file.size > 4 * 1024 * 1024) {
        setStatus("请选择不超过 4 MiB 的 JSON 结果包。");
        return;
      }
      try {
        const content = await file.text();
        const transfer = JSON.parse(content);
        if (transfer.format !== "dbfox.python.output.v1" || !/^py_[0-9a-f]{32}$/.test(transfer.exchange_id)
            || (packet && transfer.exchange_id !== packet.exchange_id)) throw new Error("Invalid exchange");
        if (epoch === outputEpoch.current) setOutput({ id: transfer.exchange_id, content });
      } catch { if (epoch === outputEpoch.current) setStatus("无法核对 JSON 文件所属的交换。"); }
    }

    return h("section", { className: "dbfox-data-compute", "aria-label": "数据计算" },
      h("h2", null, "数据计算"),
      h("p", null, "对当前会话已授权的数据集编写只读 SQL。快照按查询范围保存，预览仅展示部分结果。"),
      catalog?.capture_sources.length
        ? h("details", null, h("summary", null, "从只读开发或测试库捕获查询结果"),
            h("label", null, "数据源", h("select", { value: sourceId, disabled: busy, onChange: (e) => setSourceId(e.target.value) },
              h("option", { value: "" }, "请选择数据源"),
              catalog.capture_sources.map((source) => h("option", { key: source.database_id, value: source.database_id }, source.name)))),
            h("label", null, "捕获 SQL", h("textarea", { value: captureSql, maxLength: 8192, disabled: busy, spellCheck: false,
              onChange: (e) => setCaptureSql(e.target.value) })),
            h("button", { type: "button", disabled: !chosen || !captureSql.trim() || busy,
              onClick: () => void action("datasets.capture", { ...ref(chosen), sql: captureSql }, finish) }, "保存输入快照"))
        : null,
      h("form", { onSubmit: (e) => { e.preventDefault(); setQuery({ search, offset: 0 }); } },
        h("label", null, "搜索数据集或字段", h("input", { value: search, maxLength: 120, onChange: (e) => setSearch(e.target.value) })),
        h("button", { type: "submit" }, "搜索"),
        h("button", { type: "button", onClick: () => setRevision((value) => value + 1) }, "刷新")),
      h("ul", { className: "dbfox-data-compute__catalog" },
        visibleItems.map((item) => {
          const selected = inputs.some((entry) => entry.database_id === item.database_id);
          return h("li", { key: item.database_id },
            h("label", null, h("input", { type: "checkbox", disabled: busy || (!selected && inputs.length >= 4),
              checked: selected, onChange: () => select(item) }), item.name + " · " + item.row_count + " 行"),
            h("small", null, item.columns.map((column) => column.name).join(" · ")
              + (item.column_count > item.columns.length ? " …" : "")),
            h("button", { type: "button", disabled: busy,
              "aria-label": "查看字段 " + item.name, onClick: () => {
                setDescription(null);
                void action("datasets.describe", ref(item), setDescription);
              } }, "字段"),
            item.has_program ? h("button", { type: "button", disabled: busy,
              onClick: () => void action("datasets.program", ref(item), (saved) => {
                const bindings = saved.source.computation.inputs;
                setProgram(saved.program);
                setInputs(bindings.map((binding) => ({
                  alias: binding.alias, database_id: binding.resource.id, resource_version: binding.resource.version,
                  name: visibleItems.find((candidate) => candidate.database_id === binding.resource.id)?.name ?? binding.resource.id,
                })));
                setStatus("已恢复程序和原输入版本。再次执行会生成新的结果。");
              }) }, "载入程序") : null);
        })),
      catalog && visibleItems.length === 0 ? h("p", null, "没有匹配的授权数据集。可先在当前会话导入表格或保存查询快照。") : null,
      h("div", null,
        query.offset > 0 ? h("button", { type: "button", onClick: () => setQuery({ ...query, offset: Math.max(0, query.offset - 30) }) }, "上一页") : null,
        Number.isInteger(catalog?.next_offset) ? h("button", { type: "button", onClick: () => setQuery({ ...query, offset: catalog.next_offset }) }, "下一页") : null),
      description ? h("section", { "aria-label": "数据字段" }, h("h3", null, description.name),
        description.python_execution ? h("p", null, description.python_execution === "local_python" ? "本机 Python · 数据准备流程" : "外部提交 · 执行未经验证") : null,
        h("ul", null, description.columns.map((column) => h("li", { key: column.name },
          column.name + " · " + column.type))),
        h("button", { type: "button", onClick: () => setDescription(null) }, "收起字段")) : null,
      h("h3", null, "输入别名"),
      inputs.map((item) => h("div", { key: item.database_id },
        h("label", null, item.name, h("input", { value: item.alias, maxLength: 32, disabled: busy, spellCheck: false,
          onChange: (e) => setInputs(inputs.map((one) => one.database_id === item.database_id ? { ...one, alias: e.target.value } : one)) })),
        h("button", { type: "button", disabled: busy, onClick: () => select(item), "aria-label": "移除 " + item.name }, "移除"))),
      h("label", null, "只读计算 SQL", h("textarea", { value: program, maxLength: 8192, disabled: busy,
        spellCheck: false, placeholder: "使用输入别名编写 SELECT …", onChange: (e) => setProgram(e.target.value) })),
      h("button", { type: "button", disabled: busy || !canCompute,
        onClick: () => void action("datasets.compute", { inputs: inputs.map(({ alias, ...item }) => ({ alias, ...ref(item) })),
          language: "sql", program }, finish) }, busy ? "处理中…" : "运行并保存结果"),
      h("details", null, h("summary", null, "验证计划"),
        h("p", null, "在当前项目的原会话固定已完成分析的输入版本、SQL 和原结果。重新运行会创建一份独立结果。"),
        h("button", { type: "button", disabled: busy, onClick: () => void action("datasets.plans.list",
          { offset: 0 }, (result) => { setPlans(result.plans); setPlanNext(result.next_offset); }) }, "打开计划列表"),
        planNext !== null ? h("button", { type: "button", disabled: busy, onClick: () => void action("datasets.plans.list",
          { offset: planNext }, (result) => { setPlans([...plans, ...result.plans]); setPlanNext(result.next_offset); }) }, "查看更多计划") : null,
        receipt?.source ? h("div", null,
          h("label", null, "计划名称", h("input", { value: planTitle, maxLength: 100, disabled: busy,
            onChange: (e) => setPlanTitle(e.target.value) })),
          h("button", { type: "button", disabled: busy || !planTitle.trim(), onClick: () => void action("datasets.plans.save",
            { ...ref(receipt), title: planTitle }, (plan) => {
              setPlanOpen({ plan, recent_runs: [] }); setPlans([plan, ...plans]); setPlanTitle("");
            }) }, "将当前结果固定为计划")) : null,
        h("ul", null, plans.map((item) => h("li", { key: item.plan_id },
          h("button", { type: "button", disabled: busy, onClick: () => {
            setPlanOpen(null);
            void action("datasets.plans.open", { plan_id: item.plan_id }, setPlanOpen);
          } }, item.title)))),
        planOpen ? h("section", { "aria-label": "计划详情" },
          h("h3", null, planOpen.plan.title),
          h("p", null, "原结果 · " + planOpen.plan.original.row_count + " 行 · " + planOpen.plan.original.database_id),
          h("pre", null, planOpen.plan.program),
          h("ul", null, planOpen.plan.inputs.map((item) => h("li", { key: item.alias },
            item.alias + " · " + item.resource.version))),
          h("button", { type: "button", disabled: busy, onClick: () => void action("datasets.plans.rerun",
            { plan_id: planOpen.plan.plan_id, confirm_exact_versions: true }, ({ receipt: result, outcome }) => {
              finish(result);
              setPlanOpen({ ...planOpen, recent_runs: [outcome, ...planOpen.recent_runs] });
            }) }, "按原版本重新运行"),
          h("ul", null, planOpen.recent_runs.map((item) => h("li", { key: item.database_id },
            h("span", null, item.row_count + " 行 · " + (item.captured_values_match === true ? "快照值相同"
              : item.captured_values_match === false ? "快照值或结构不同" : "未比较值")),
            host.workbench?.openArtifact ? h("button", { type: "button", disabled: busy, onClick: async () => {
              try {
                await host.workbench.openArtifact({ projectId, sessionId, runId: item.run_id,
                  artifactId: item.snapshot_artifact_id }, { workbenchScopeId });
              } catch { setStatus("无法打开本次运行的结果。"); }
            } }, "打开历史结果") : null)))) : null),
      h("details", null, h("summary", null, "Python 手动交换"),
        h("p", null, "DBFox 不执行包内代码。只在你控制的可信环境处理。导入验证数据格式与来源，不证明代码执行。"),
        h("label", null, "待审核的 Python 源码", h("textarea", { value: python, maxLength: 8192, disabled: busy || Boolean(packet),
          spellCheck: false, onChange: (e) => setPython(e.target.value) })),
        packet ? h("div", null,
          h("button", { type: "button", disabled: busy, onClick: downloadPacket }, "下载数据与源码"),
          h("button", { type: "button", disabled: busy, onClick: () => void action("datasets.python.cancel",
            { exchange_id: packet.exchange_id }, clearPacket) }, "取消交换"))
          : h("button", { type: "button", disabled: busy || !canExport,
              onClick: () => void action("datasets.python.prepare", {
                inputs: inputs.map(({ alias, ...item }) => ({ alias, ...ref(item) })), program: python, mode: "manual",
              }, (exported) => { clearPacket(); setImported(null); setPacket(exported); }) }, "准备手动交换"),
        h("label", null, "选择外部生成的 JSON", h("input", { type: "file", accept: ".json,application/json", disabled: busy,
          onChange: (e) => void readOutput(e.target.files?.[0]) })),
        output ? h("label", null, h("input", { type: "checkbox", checked: consent, disabled: busy,
          onChange: (e) => setConsent(e.target.checked) }), "我审核并接受这份外部结果，执行未经 DBFox 验证") : null,
        h("button", { type: "button", disabled: busy || !consent || !output,
          onClick: () => void action("datasets.python.import", {
            exchange_id: output.id, document: output.content, accepts_unverified_execution: true,
          }, (result) => {
            setImported(result); clearPacket();
            setRevision((value) => value + 1);
          }) }, "导入为数据集"),
        imported ? h("p", null, "已导入 " + imported.row_count + " 行，可选为后续输入。执行未经验证。") : null),
      status ? h("p", { role: "status" }, status) : null,
      receipt ? h("aside", { "aria-label": "计算结果" },
        h("strong", null, "已保存 " + receipt.row_count + " 行"),
        receipt.messages.map((message, index) => h("p", { key: index }, message)),
        receipt.source ? h("details", null, h("summary", null, "输入来源"),
          h("ul", null, receipt.source.computation.inputs.map((binding) => h("li", { key: binding.alias },
            binding.alias + " · " + binding.input_rows + " 行 · " + binding.resource.version)))) : null,
        host.workbench?.openArtifact ? h("button", { type: "button", disabled: busy, onClick: openReceipt }, "打开结果快照") : null,
        h("button", { type: "button", disabled: busy,
          onClick: () => onAsk({ label: "计算结果快照", artifactId: receipt.snapshot_artifact_id }) }, "加入对话")) : null);
  }

  host.dockViews.register({
    viewType: VIEW,
    preferredWidth: 650,
    icon: () => h(host.ui.Icon, { name: "terminal", size: 16 }),
    resolveTitle: () => "数据计算",
    isVisible: (view, context) => view.projectId === context.activeProjectId && view.sessionId === context.activeConversationId,
    render: (view, context) => view.projectId === context.activeProjectId && view.sessionId === context.activeConversationId
      ? h(ComputeWorkbench, { key: view.sessionId, projectId: view.projectId, sessionId: view.sessionId, workbenchScopeId: context.workbenchScopeId, onAsk: context.onAsk })
      : null,
  });
  return (projectId, sessionId) => host.dockViews.open({
    viewKey: "dataset-compute:" + sessionId, viewType: VIEW, closeable: true,
    title: "数据计算", projectId, sessionId,
  }, true);
}
