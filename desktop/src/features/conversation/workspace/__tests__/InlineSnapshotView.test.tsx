import { StrictMode } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { agentApi } from "../../../../lib/api/agent";
import { DATAFRAME_REPRESENTATION_TYPE as dataframe } from "../../../../lib/api/representation";
import { useConversationStore } from "../../../../stores/conversationStore";
import { selectActiveWorkbench, useWorkspaceStore } from "../../../../stores/workspaceStore";
import { InteractiveDock } from "../../../generatedUi/InteractiveDocument";
import type { AssistantMessageItem, ConversationArtifact, ConversationDetail, ConversationRun } from "../../../../types/conversation";
import { AgentTimeline } from "../AgentTimeline";

const id = "artifact_example";
const run: ConversationRun = {
  id: "run", session_id: "session", input_id: "input", session_sequence: 1, user_message_id: "user",
  question: "检查样例", status: "completed", version: 1, cancel_requested: false, result: {}, error: null,
};
const detail: ConversationDetail = {
  protocol_version: 2, id: "session", title: "示例", project_id: "project", context_epoch: 1,
  resource_intents: [], runs: [run], items: [],
};
const resource = { kind: "example.source", id: "source", version: "stamp" };
const snapshot: ConversationArtifact = {
  id, title: "查询结果快照", type: "example.snapshot", version: 3, schema_version: 2,
  session_id: run.session_id, run_id: run.id, status: "completed", visibility: "primary",
  payload: { evidenceKind: "query_snapshot", backend: "duckdb_dataset", queryFingerprint: "hash",
    rowCount: 4, columns: ["门店", "件数"], datasourceGeneration: "stamp", sha256: "a".repeat(64),
    capturedAt: "2026-12-13T00:00:00Z" },
  resource_refs: [resource], relations: [], provenance: {},
};
const spec = '["rows",1,3,"门店","件数"]';
const fence = (value: string) => "```dbfox-ui-v1\n" + value + "\n```";
function message(block = fence(spec)): AssistantMessageItem {
  return {
    id: "assistant", session_id: run.session_id, run_id: run.id, revision: 2, sequence: 2,
    created_at: "2026-12-13T00:00:00Z", type: "message", status: "completed",
    payload: {
      role: "assistant", phase: "final_answer", completion_disposition: "complete", limitation_codes: [],
      content: `已核对。{{cite:${id}}}\n\n${block}\n\n保留结论。`,
      artifact_refs: [{ artifact_id: id }], evidence: [{
        id: "evidence", claim_id: "claim", artifact_id: id, label: "已核对。", observed_at: "2026-12-13T00:00:00Z",
        locator: { kind: "artifact", value: { artifact_id: id, citation_index: 1 } },
      }],
    },
  };
}
const descriptor = {
  representation_type: dataframe, version: 1,
  operations: [{ name: "page", purpose: "model_read" as const, result_kind: "json" as const }],
};
const result = {
  representation_type: dataframe, representation_version: 1, operation: "page", consistency: "durable_snapshot" as const,
  source_version: "stamp", source_fingerprint: "hash", read_id: "read", read_at: "2026-12-13T00:00:01Z",
  original_observed_at: "2026-12-13T00:00:00Z",
  payload: { page: 1, page_size: 20, source_truncated: false, has_next_page: false, latency_ms: 0, fields: [
    { key: "a", name: "门店", type: "string", nullable: true, values: ["北", "南", "北", "<button>删除</button>"] },
    { key: "b", name: "件数", type: "number", nullable: false, values: [80, 70, 90, 60] },
  ] },
};
const view = (item = message(), artifacts = [snapshot], owner = run, evidence = vi.fn()) =>
  <StrictMode><AgentTimeline items={[item]} artifacts={artifacts} run={owner} onOpenEvidence={evidence} /></StrictMode>;
const open = () => fireEvent.click(screen.getByRole("button", { name: "查看快照" }));

describe("accepted chat snapshot views", () => {
  it("carries derived controls across chat and dock without storing source in the tab", async () => {
    const previous = useWorkspaceStore.getState();
    const item = message(['```dbfox-ui', '{"title":"步长","state":{"n":1},"computed":{"twice":"n * 2"}}',
      '<button data-set="n" data-value="n+1">增加</button><output data-text="twice"></output>', '```'].join("\n"));
    useConversationStore.setState({ detailById: { session: { ...detail, items: [item] } } });
    useWorkspaceStore.setState({ activeProjectId: "project", mainSurfaceByProject: {
      project: { kind: "conversation", conversationId: "session" },
    } });
    try {
      const chat = render(view(item));
      fireEvent.click(await screen.findByText("增加"));
      fireEvent.click(screen.getByText("展开"));
      const [tab] = selectActiveWorkbench(useWorkspaceStore.getState()).tabs;
      expect(JSON.stringify(tab)).not.toContain("data-set");
      chat.unmount();
      render(<InteractiveDock tab={tab} />);
      expect(screen.getByText("4")).toBeTruthy();
      fireEvent.click(screen.getByText("增加"));
      expect(screen.getByText("6")).toBeTruthy();
    } finally { useWorkspaceStore.setState(previous); }
  });
  it("binds reactive view filters to the cited version and drops stale rows after parameter changes", async () => {
    vi.mocked(agentApi.readArtifactRepresentation).mockResolvedValue({
      ...result, payload: { ...result.payload, row_count: 4 },
    });
    const block = ["```dbfox-ui", JSON.stringify({
      title: "分布", source: 1, version: 3, fields: ["门店", "件数"], state: { floorValue: 50 },
      filters: [{ field: "件数", operator: "gte", bind: "floorValue" }],
    }), '<label>起点<input type="number" data-bind="floorValue"></label>',
    '<p data-each="rows" data-text="datum.件数"></p>', "```"].join("\n");
    render(view(message(block)));
    const read = await screen.findByRole("button", { name: "读取数据" }, { timeout: 5000 });
    expect(agentApi.readArtifactRepresentation).not.toHaveBeenCalled();
    fireEvent.click(read);
    expect(await screen.findByText("80")).toBeTruthy();
    expect(agentApi.readArtifactRepresentation).toHaveBeenCalledWith(id, dataframe, {
      operation: "page", parameters: { page: 1, page_size: 20, count_mode: "exact",
        filters: [{ field: "件数", operator: "gte", value: 50 }] },
    }, expect.any(AbortSignal), "session");
    fireEvent.change(screen.getByRole("spinbutton"), { target: { value: "90" } });
    expect(screen.queryByText("80")).toBeNull();
    expect(agentApi.readArtifactRepresentation).toHaveBeenCalledTimes(1);
  });
  beforeEach(() => {
    useConversationStore.setState({ detailById: { session: detail } });
    vi.spyOn(agentApi, "listArtifactRepresentations").mockResolvedValue([descriptor]);
    vi.spyOn(agentApi, "readArtifactRepresentation").mockResolvedValue(result);
  });
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    useConversationStore.setState({ detailById: {} });
  });

  it("mixes Evidence, text and one consented snapshot read; updates locally and resets on scope change", async () => {
    const evidence = vi.fn();
    const ui = render(view(message(), [snapshot], run, evidence));
    expect(screen.getByText("保留结论。")).toBeTruthy();
    fireEvent.click(screen.getByRole("link", { name: "查看证据：查询结果快照" }));
    expect(evidence).toHaveBeenCalledWith(message().payload.evidence[0]);
    expect(agentApi.listArtifactRepresentations).not.toHaveBeenCalled();
    open();
    const choice = await screen.findByRole("combobox");
    expect(screen.queryByRole("button", { name: "删除" })).toBeNull();
    expect(screen.getByText("70")).toBeTruthy();
    fireEvent.change(choice, { target: { value: "0" } });
    expect(screen.queryByText("70")).toBeNull();
    expect(screen.getByText("90")).toBeTruthy();
    expect(screen.getByText(/本页匹配/).textContent).toContain("2 / 4");
    ui.rerender(view());
    expect(screen.queryByText("70")).toBeNull();
    expect(agentApi.listArtifactRepresentations).toHaveBeenCalledExactlyOnceWith(id, expect.any(AbortSignal), "session");
    expect(agentApi.readArtifactRepresentation).toHaveBeenCalledExactlyOnceWith(id, dataframe, {
      operation: "page", parameters: { page: 1, page_size: 20, count_mode: "none" },
    }, expect.any(AbortSignal), "session");
    act(() => useConversationStore.setState({ detailById: { session: { ...detail, context_epoch: 2 } } }));
    expect(screen.queryByRole("table")).toBeNull();
    expect(agentApi.readArtifactRepresentation).toHaveBeenCalledTimes(1);
  });

  it("labels partial coverage and distinguishes null, strings, numbers and booleans in counts", async () => {
    const fields = result.payload.fields.map(f => ({ ...f, values: Array(5).fill([1, "1", null, false]).flat() }));
    vi.mocked(agentApi.readArtifactRepresentation).mockResolvedValue({
      ...result, payload: { ...result.payload, fields, has_next_page: true },
    });
    render(view(message(fence('["counts",1,3,"门店"]')), [{ ...snapshot, payload: { ...snapshot.payload, rowCount: 35 } }]));
    open();
    const select = await screen.findByRole("combobox");
    expect(screen.queryByRole("table")).toBeNull();
    expect(screen.getAllByRole("option")).toHaveLength(5);
    fireEvent.change(select, { target: { value: "1" } });
    expect(screen.getByText(/本页匹配/).textContent).toContain("5 / 20 行 · 仅快照前 20 行，非全部结果");
    expect(agentApi.readArtifactRepresentation).toHaveBeenCalledTimes(1);
  });

  it.each([
    "not a fence", fence("not json"), fence('["script",1,3,"门店"]'), fence('["rows",1,3,"门店","件数","onClick"]'),
    fence('["rows",1,3,"门店","eval()"]'), fence('["rows",1,3,"门店","其他"]'), fence('["counts",2,3,"门店"]'),
    fence('["counts",1,1,"门店"]'), fence(spec).slice(0, -3), fence(spec) + "\n\n" + fence(spec),
    fence(spec).split("\n").map(line => "> " + line).join("\n"), fence("x".repeat(513)),
  ])("keeps untrusted or incomplete block %s inert", block => {
    const { container } = render(view(message(block)));
    expect(container.textContent).toContain("保留结论。");
    expect(screen.queryByText("查看快照")).toBeNull();
    expect(agentApi.listArtifactRepresentations).not.toHaveBeenCalled();
    expect(agentApi.readArtifactRepresentation).not.toHaveBeenCalled();
  });

  it("never binds drafts, partial runs, stale, non-public, cross-scope, unreferenced or ambiguous objects", () => {
    const final = message();
    const ui = render(view({ ...final, status: "in_progress" }));
    const candidates = [
      view(final, [snapshot], { ...run, status: "running" }),
      view(final, [snapshot], { ...run, id: "other" }),
      view({ ...final, payload: { ...final.payload, artifact_refs: [] } }),
      view({ ...final, payload: { ...final.payload, evidence: [] } }),
      view({ ...final, payload: { ...final.payload, content: "{{cite:artifact_wrong}}" + final.payload.content } }),
      view({ ...final, payload: { ...final.payload, phase: "commentary" } }),
      view({ ...final, payload: { ...final.payload, completion_disposition: "bounded_partial" } }),
      view(final, [snapshot, { ...snapshot, visibility: "internal" }]),
      ...([{ status: "stale" }, { visibility: "internal" }, { session_id: "foreign" }, { run_id: "foreign" },
        { payload: { ...snapshot.payload, backend: "sql_reexecution" } }, { resource_refs: [] }] as Partial<ConversationArtifact>[])
        .map(part => view(final, [{ ...snapshot, ...part }])),
    ];
    expect(screen.queryByText("查看快照")).toBeNull();
    for (const candidate of candidates) {
      ui.rerender(candidate);
      expect(screen.queryByText("查看快照")).toBeNull();
    }
    expect(agentApi.listArtifactRepresentations).not.toHaveBeenCalled();
    expect(agentApi.readArtifactRepresentation).not.toHaveBeenCalled();
  });

  it.each(["denied", "unknown", "stream", "live"])("rejects %s discovery before page access", async kind => {
    const list = vi.mocked(agentApi.listArtifactRepresentations);
    if (kind === "denied") list.mockRejectedValue(new Error("private detail"));
    else list.mockResolvedValue([{ ...descriptor, version: kind === "unknown" ? 2 : 1,
      operations: [{ name: "page", result_kind: kind === "stream" ? "stream" : "json",
        purpose: kind === "live" ? null : "model_read" }] }]);
    render(view());
    open();
    expect(await screen.findByText(/无法核对快照/)).toBeTruthy();
    expect(screen.queryByText(/private detail/)).toBeNull();
    expect(agentApi.readArtifactRepresentation).not.toHaveBeenCalled();
  });

  it.each(["denied", "live", "wrongSource", "wrongVersion", "wrongPage", "wrongFields", "truncated"])(
    "rejects %s read without retry or disclosure", async kind => {
      const read = vi.mocked(agentApi.readArtifactRepresentation);
      if (kind === "denied") read.mockRejectedValue(new Error("private detail"));
      else read.mockResolvedValue({ ...result,
        consistency: kind === "live" ? "live_reexecution" : "durable_snapshot",
        source_version: kind === "wrongVersion" ? "wrong" : "stamp",
        source_fingerprint: kind === "wrongSource" ? "wrong" : "hash",
        payload: { ...result.payload, page: kind === "wrongPage" ? 2 : 1,
          source_truncated: kind === "truncated",
          fields: kind === "wrongFields" ? [...result.payload.fields].reverse() : result.payload.fields },
      });
      render(view());
      open();
      expect(await screen.findByText(/无法核对快照/)).toBeTruthy();
      expect(screen.queryByText(/private detail/)).toBeNull();
      expect(screen.queryByText("80")).toBeNull();
      expect(read).toHaveBeenCalledTimes(1);
    },
  );

  it.each([Number.MAX_SAFE_INTEGER + 1, "x".repeat(513)])("does not misrepresent unsupported values", async cell => {
    const fields = result.payload.fields.map(f => ({ ...f, values: [cell, ...f.values.slice(1)] }));
    vi.mocked(agentApi.readArtifactRepresentation).mockResolvedValue({ ...result, payload: { ...result.payload, fields } });
    render(view());
    open();
    expect(await screen.findByText(/无法核对快照/)).toBeTruthy();
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("aborts on scope change; stale asynchronous responses do not restore visible data", async () => {
    let finish!: (data: typeof result) => void;
    const delayed = new Promise<typeof result>(resolve => { finish = resolve; });
    const read = vi.mocked(agentApi.readArtifactRepresentation).mockReturnValue(delayed);
    const ui = render(view());
    open();
    await waitFor(() => expect(read).toHaveBeenCalledTimes(1));
    ui.rerender(view(message(), []));
    expect(read.mock.calls[0][3]?.aborted).toBe(true);
    await act(async () => finish(result));
    expect(screen.queryByText("80")).toBeNull();
  });
});

describe("generated analysis surfaces", () => {
  const raw = (source: number | string = 1) => [
    { surface: "analysis", title: "门店分析", source, version: 3, columns: 2 },
    { put: { type: "select", id: "stores", title: "选择门店", field: "门店" } },
    { put: { type: "count", id: "count", title: "匹配数量", where: "stores" } },
    { put: { type: "table", id: "items", title: "门店明细", fields: ["门店", "件数"], where: "stores" } },
    { put: { type: "bars", id: "bars", title: "门店分布", field: "门店", where: "stores" } },
  ];
  const text = () => raw().map(line => JSON.stringify(line)).join("\n");
  const block = (value: string) => "```dbfox-ui-v2\n" + value + "\n```";
  beforeEach(() => {
    useConversationStore.setState({ detailById: { session: detail } });
    vi.spyOn(agentApi, "listArtifactRepresentations").mockImplementation(async id => id === snapshot.id ? [descriptor] : []);
    vi.spyOn(agentApi, "readArtifactRepresentation").mockResolvedValue(result);
  });
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    useConversationStore.setState({ detailById: {} });
  });

  it("progressively renders complete frames without reads, then connects filter, table, count and bars", async () => {
    const running = { ...run, status: "running" } as ConversationRun;
    const preview = message();
    preview.status = "in_progress";
    preview.payload.content = "```dbfox-ui-v2\n" + text() + '\n{"put":';
    const component = render(view(preview, [snapshot], running));
    expect(screen.getByText("门店分析")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "读取数据" })).toBeNull();
    expect(agentApi.readArtifactRepresentation).not.toHaveBeenCalled();
    const history = text() + '\n{"put":{"type":"count","id":"count","title":"筛选数量","where":"stores"}}';
    component.rerender(view(message(block(history))));
    expect(screen.queryByText("匹配数量")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "读取数据" }));
    const select = await screen.findByRole("combobox", { name: "选择门店" });
    expect(screen.getByRole("table", { name: "门店明细" })).toBeTruthy();
    expect(screen.getByText("70")).toBeTruthy();
    fireEvent.change(select, { target: { value: "0" } });
    expect(screen.queryByText("70")).toBeNull();
    expect(screen.getByText("筛选数量：").textContent).toContain("2");
    expect(screen.getByRole("meter", { name: '门店分布："北"' })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "清除筛选" }));
    expect(screen.getByText("70")).toBeTruthy();
    expect(screen.getByText("筛选数量：").textContent).toContain("4");
    expect(agentApi.readArtifactRepresentation).toHaveBeenCalledTimes(1);
  });

  it("appends only the selected filter and source to the owning chat draft", async () => {
    const previous = useWorkspaceStore.getState();
    try {
      useWorkspaceStore.setState({ activeProjectId: "project", mainSurfaceByProject: {
        project: { kind: "conversation", conversationId: "session" },
      } });
      useWorkspaceStore.getState().setDraftInput("保留原问题");
      render(view(message(block(text()))));
      fireEvent.click(screen.getByRole("button", { name: "读取数据" }));
      fireEvent.change(await screen.findByRole("combobox"), { target: { value: "0" } });
      const ask = screen.getByRole("button", { name: "请 Agent 核对" });
      fireEvent.click(ask);
      const { draftInput, references } = selectActiveWorkbench(useWorkspaceStore.getState());
      expect(draftInput).toContain("保留原问题\n\n请核对「门店分析」");
      expect(draftInput).toContain('快照 v3，共 4 行。\n当前筛选："门店" = "北"');
      expect(draftInput).not.toMatch(/南|80|90|删除/);
      expect(references).toEqual([{ artifactId: id, label: "门店分析 · 来源快照" }]);
      act(() => useWorkspaceStore.getState().openConversationCenter("other"));
      fireEvent.click(ask);
      expect(selectActiveWorkbench(useWorkspaceStore.getState()).references).toEqual([]);
      expect(selectActiveWorkbench(useWorkspaceStore.getState()).draftInput).toBeFalsy();
    } finally { useWorkspaceStore.setState(previous); }
  });

  it.each([
    () => text() + '\n{"put":{"type":"script","id":"escape","code":"test"}}',
    () => text() + '\n{"remove":"stores"}',
    () => text().replace('"source":1', '"source":"artifact_example"'),
    () => text().replace('"version":3', '"version":4'),
  ])("rejects invalid commands, relation substitutions and unavailable versions", makeSpec => {
    render(view(message(block(makeSpec()))));
    expect(screen.queryByRole("button", { name: "读取数据" })).toBeNull();
    expect(agentApi.readArtifactRepresentation).not.toHaveBeenCalled();
  });

  it("reopens the same renderer in the workbench and only follows the persisted source relation", async () => {
    const { ArtifactViewHost } = await import("../../../workspace/artifacts/ArtifactViewHost");
    const [header, ...commands] = raw(snapshot.id);
    const saved = {
      id: "surface_artifact", type: "dbfox.visualization.generated_surface", schema_version: 1,
      title: "门店分析", session_id: "session", status: "completed", visibility: "primary",
      payload: { ...header, nodes: commands.map(line => {
        if (!("put" in line)) return null;
        return line.put?.type === "count" ? { ...line.put, where: null } : line.put;
      }) },
      relations: [{ relation: "derived_from", artifact_id: snapshot.id }],
    };
    const onAsk = vi.fn();
    const component = render(<ArtifactViewHost artifact={saved} surface="workspace" onToast={vi.fn()} onAsk={onAsk}
      resolveArtifact={() => snapshot} />);
    fireEvent.click(screen.getByRole("button", { name: "读取数据" }));
    expect(await screen.findByRole("table", { name: "门店明细" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "请 Agent 核对" }));
    expect(onAsk).toHaveBeenCalledTimes(1);
    expect(onAsk).toHaveBeenCalledWith(expect.stringContaining("快照 v3，共 4 行"));
    component.rerender(<ArtifactViewHost artifact={{ ...saved, relations: [] }} surface="workspace"
      onToast={vi.fn()} resolveArtifact={() => snapshot} />);
    expect(screen.queryByRole("table")).toBeNull();
    expect(screen.getByText("交互界面未绑定到可用的数据源。")).toBeTruthy();
  });
});
