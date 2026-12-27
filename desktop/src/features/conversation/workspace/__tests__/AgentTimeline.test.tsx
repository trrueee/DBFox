import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type {
  AssistantMessageItem,
  ConversationArtifact,
  ConversationRun,
  ConversationRunItem,
  FunctionCallItem,
  FunctionCallOutputItem,
  PlanItem,
  UserMessageItem,
} from "../../../../types/conversation";
import { AgentTimeline } from "../AgentTimeline";
import { useDlcStore } from "../../../dlc/extensionStore";

const base = {
  session_id: "session-1",
  run_id: "run-1",
  turn_id: "turn-1",
  revision: 1,
  created_at: "2026-07-28T00:00:00Z",
} as const;

describe("AgentTimeline", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    useDlcStore.getState().reset();
  });

  it("accepts a distinct landmark name when multiple timelines share a page", () => {
    render(
      <AgentTimeline
        ariaLabel="流式回答时间线"
        run={run()}
        items={[]}
        artifacts={[]}
      />,
    );

    expect(screen.getByRole("region", { name: "流式回答时间线" })).toBeTruthy();
  });

  it("keeps messages, calls, outputs, and the final answer in canonical sequence", () => {
    const items: ConversationRunItem[] = [
      user("检查订单", 1),
      assistant("我先检查订单表和相关字段。", "commentary", 2),
      call(3),
      output(4),
      assistant("订单表结构已确认，接下来汇总当前数据。", "commentary", 5, "turn-2"),
      assistant("共有 42 条订单。", "final_answer", 6, "turn-3"),
    ];

    const { container } = renderTimeline(items);
    const timelineText = container.querySelector(".conv-agent-timeline")?.textContent || "";
    expect(timelineText.indexOf("我先检查")).toBeLessThan(timelineText.indexOf("读取订单结构"));
    expect(timelineText.indexOf("读取订单结构")).toBeLessThan(timelineText.indexOf("结构已确认"));
    expect(timelineText.indexOf("结构已确认")).toBeLessThan(timelineText.indexOf("共有 42"));
  });

  it("copies the delivered Markdown without tool activity or commentary", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal("navigator", { clipboard: { writeText } });
    const answer = "## 分析结果\n\n共 **42** 条。";
    renderTimeline([assistant("正在检查", "commentary", 1), call(2), output(3), assistant(answer, "final_answer", 4)]);
    fireEvent.click(screen.getByRole("button", { name: "复制回答原文" }));
    expect(writeText).toHaveBeenCalledWith(answer);
    expect(await screen.findByText("已复制")).toBeTruthy();
  });

  it("shows a local failure when clipboard access is denied", async () => {
    vi.stubGlobal("navigator", { clipboard: { writeText: vi.fn().mockRejectedValue(new Error("denied")) } });
    renderTimeline([assistant("分析结果", "final_answer", 1)]);
    fireEvent.click(screen.getByRole("button", { name: "复制回答原文" }));
    expect(await screen.findByText(/无法写入剪贴板/)).toBeTruthy();
  });

  it("does not offer a failed draft as a delivered answer", () => {
    const { container } = renderTimeline([assistant("待核对", "final_answer", 1)], { status: "failed" });
    expect(container.querySelector(".dbfox-message__actions")).toBeNull();
  });

  it("reveals real function arguments and output without tool-name presentation mappings", () => {
    renderTimeline([call(1), output(2)]);

    fireEvent.click(screen.getByText("读取订单结构"));
    expect(screen.getByTitle("查找信息")).toBeTruthy();
    // Terminal tool rows are icon-only: no "已完成" word on the quiet row.
    expect(screen.queryByText("已完成")).toBeNull();
    expect(screen.getByText("schema_describe_table")).toBeTruthy();
    expect(screen.getByText(/orders/)).toBeTruthy();
    expect(screen.getByText("已读取 12 个字段")).toBeTruthy();
  });

  it("does not render a cancelled assistant message", () => {
    const cancelled = assistant("候选答案", "commentary", 1);
    cancelled.status = "cancelled";
    renderTimeline([cancelled]);
    expect(screen.queryByText("候选答案")).toBeNull();
  });

  it("renders a terminal answer when the provider omits phase", () => {
    const answer = assistant("这是最终答案。", null, 1);
    answer.payload.completion_disposition = "complete";
    const { container } = renderTimeline([answer]);

    expect(screen.getByText("这是最终答案。")).toBeTruthy();
    expect(container.querySelector(".conv-answer-document")).toBeTruthy();
  });

  it("keeps one presentation contract while an assistant message becomes terminal", () => {
    const streaming = assistant("## 分析结果\n\n订单保持增长。", null, 1);
    streaming.status = "in_progress";
    const { container, rerender } = renderTimeline([streaming], { status: "running" });

    const streamingArticle = container.querySelector(".conv-agent-message");
    expect(streamingArticle?.classList.contains("dbfox-message--assistant")).toBe(true);
    expect(streamingArticle?.querySelector(".conv-answer-document")).toBeTruthy();
    expect(streamingArticle?.getAttribute("data-streaming-reveal")).toBe("true");
    expect(screen.queryByRole("button", { name: "复制回答原文" })).toBeNull();

    const completed = {
      ...streaming,
      status: "completed" as const,
      payload: { ...streaming.payload, completion_disposition: "complete" as const },
    };
    rerender(
      <AgentTimeline
        run={{ ...run(), status: "completed" }}
        items={[completed]}
        artifacts={[]}
        onOpenSqlConsole={vi.fn()}
        onSelectArtifact={vi.fn()}
      />,
    );

    const completedArticle = container.querySelector(".conv-agent-message");
    expect(completedArticle?.classList.contains("dbfox-message--assistant")).toBe(true);
    expect(completedArticle?.querySelector(".conv-answer-document")).toBeTruthy();
    expect(completedArticle?.hasAttribute("data-streaming-reveal")).toBe(false);
    expect(screen.getByRole("button", { name: "复制回答原文" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "分析结果" })).toBeTruthy();
  });

  it("distinguishes a tool terminated by run failure from user cancellation", () => {
    const failedCall = call(1);
    failedCall.status = "cancelled";
    const failedOutput = output(2);
    failedOutput.status = "cancelled";
    renderTimeline([failedCall, failedOutput], {
      status: "failed",
      error: { code: "AGENT_RUNTIME_ERROR", message: "本次分析未完成，请重试。" },
    });

    expect(screen.getByText("因任务失败终止")).toBeTruthy();
    expect(screen.queryByText("已取消")).toBeNull();
  });

  it("keeps the cancelled label when the run was cancelled", () => {
    const cancelledCall = call(1);
    cancelledCall.status = "cancelled";
    const cancelledOutput = output(2);
    cancelledOutput.status = "cancelled";
    renderTimeline([cancelledCall, cancelledOutput], { status: "cancelled" });

    expect(screen.getByText("已取消")).toBeTruthy();
    expect(screen.queryByText("因任务失败终止")).toBeNull();
  });

  it("keeps an unaccepted success claim as a collapsed draft while showing the real failure and saved work", () => {
    const draft = assistant("文件已创建，所有功能已验证通过。", "final_answer", 3);
    draft.payload.completion_disposition = null;
    const { container } = renderTimeline([call(1), output(2), draft], {
      status: "failed", error: { code: "AGENT_NO_PROGRESS", message: "连续多轮没有产生新的可验证结果。" },
    }, [resultArtifact("result-1")]);
    const details = screen.getByText("未交付的回答草稿").closest("details")!;
    expect(details.open).toBe(false);
    expect(details.textContent).toContain("文件已创建，所有功能已验证通过。");
    expect(screen.getByRole("alert").textContent).toContain("任务未完成，已有结果仍可使用");
    expect(container.querySelector('[role="group"][aria-label="本次成果"]')).toBeTruthy();
  });

  it("exposes completed query results when a later step fails", () => {
    const onSelectArtifact = vi.fn();
    renderTimeline(
      [call(1), output(2)],
      {
        status: "failed",
        error: { code: "AGENT_RUNTIME_ERROR", message: "本次分析未完成，请重试。" },
      },
      [resultArtifact("result-1"), resultArtifact("result-2"), resultArtifact("result-3")],
      onSelectArtifact,
    );

    const failureAlert = screen.getByRole("alert");
    expect(failureAlert.textContent).toContain("任务未完成，已有结果仍可使用");
    expect(failureAlert.textContent).toContain("本次分析未完成，请重试。");
    // Plan progress is the plan card's job — the outcome stays one line + a way back.
    expect(failureAlert.textContent).not.toContain("步骤完成");
    fireEvent.click(screen.getByRole("button", { name: "打开已保留工件：查询结果 result-1" }));
    expect(onSelectArtifact).toHaveBeenCalledWith("result-1");
    expect(screen.queryByText("已保存结果")).toBeNull();
    expect(screen.queryByText("引用来源")).toBeNull();
    const results = screen.getByRole("group", { name: "本次成果" });
    fireEvent.click(within(results).getByRole("button", { name: "查询结果 result-1" }));
    expect(onSelectArtifact).toHaveBeenCalledWith("result-1");
  });

  it("coordinates failed Plan progress, blocked work, recovery, and safe technical details", () => {
    const failedPlan = planItem("result-1");
    failedPlan.status = "failed";
    failedPlan.payload.steps = [
      { id: "step-1", title: "读取订单", status: "completed", artifact_ids: ["result-1"] },
      { id: "step-2", title: "核对联盟渠道", status: "blocked", note: "缺少联盟渠道读取权限。" },
      { id: "step-3", title: "整理结论", status: "skipped" },
    ];

    renderTimeline(
      [failedPlan],
      {
        status: "failed",
        error: { code: "AGENT_RUNTIME_ERROR", message: "本次分析未完成，请调整权限后继续。" },
      },
      [resultArtifact("result-1")],
    );

    const alert = screen.getByRole("alert");
    expect(alert.textContent).toContain("任务未完成");
    expect(alert.textContent).toContain("本次分析未完成，请调整权限后继续。");
    // Blocked/skipped step detail lives in the plan checklist, not the outcome.
    expect(alert.textContent).not.toContain("受阻步骤");
    fireEvent.click(screen.getByText("技术详情"));
    expect(screen.getByText("AGENT_RUNTIME_ERROR")).toBeTruthy();
  });

  it("renders bounded partial as a non-destructive terminal outcome with preserved work", () => {
    const partialAnswer = assistant("当前结论仅覆盖已验证渠道。", "final_answer", 2);
    partialAnswer.payload.completion_disposition = "bounded_partial";
    partialAnswer.payload.limitation_codes = ["TOOL_BUDGET_REACHED", "INSUFFICIENT_EVIDENCE"];
    const partialPlan = planItem("result-1");
    partialPlan.payload.steps = [
      { id: "step-1", title: "读取订单", status: "completed", artifact_ids: ["result-1"] },
      { id: "step-2", title: "核对联盟渠道", status: "blocked" },
      { id: "step-3", title: "整理结论", status: "skipped" },
    ];

    const { container } = renderTimeline(
      [partialPlan, partialAnswer],
      { status: "completed" },
      [resultArtifact("result-1")],
    );

    const outcome = screen.getByText("任务部分完成，已有结果仍可使用").closest('[role="status"]')!;
    expect(outcome.textContent).toContain("任务部分完成，已有结果仍可使用");
    expect(outcome.textContent).toContain("停止原因：已达到工具调用上限；现有证据不足以完成全部判断。");
    expect(container.querySelector(".conv-completion-limitation")).toBeNull();
    expect(screen.queryByText("已完成当前可验证的工作")).toBeNull();
  });

  it("keeps cancellation neutral and explains that stopped steps do not resume", () => {
    renderTimeline(
      [],
      { status: "cancelled" },
      [resultArtifact("result-1")],
    );

    const outcome = screen.getByText("任务已停止，已有结果仍可使用").closest('[role="status"]')!;
    expect(outcome.textContent).toContain("任务已停止，已有结果仍可使用");
    expect(outcome.getAttribute("data-outcome")).toBe("cancelled");
  });

  it("shows only explicitly cited artifacts as data sources", () => {
    const answer = assistant("共有 42 条订单。", "final_answer", 1);
    answer.payload.evidence = [
      {
        id: "evidence-1",
        claim_id: "claim-1",
        artifact_id: "result-2",
        label: "共有 42 条订单",
        observed_at: "2026-08-15T00:00:00Z",
        locator: {},
      },
    ];

    const draft = assistant("正在核对…", "commentary", 0);
    draft.payload.evidence = [{ ...answer.payload.evidence[0], id: "draft", artifact_id: "result-1" }];
    renderTimeline([draft, answer], {}, [resultArtifact("result-1"), resultArtifact("result-2")]);

    expect(screen.getByText("引用来源")).toBeTruthy();
    fireEvent.click(screen.getByText("引用来源").closest("summary")!);
    const sources = screen.getByText("引用来源").closest("details")!;
    expect(sources.textContent).toContain("查询结果 result-2");
    expect(sources.textContent).toContain("版本 1 · 观测于");
    expect(sources.textContent).not.toContain("查询结果 result-1");
    expect(sources.textContent).not.toContain("已保存结果");
  });

  it("routes Plan step evidence through the existing artifact selection action", () => {
    const onSelectArtifact = vi.fn();
    const artifact = resultArtifact("result-1");
    renderTimeline([planItem("result-1")], {}, [artifact], onSelectArtifact);

    fireEvent.click(screen.getByRole("button", { name: /核对订单异常/ }));
    fireEvent.click(screen.getByRole("button", { name: `打开完成证据：${artifact.title}` }));

    expect(onSelectArtifact).toHaveBeenCalledWith("result-1");
  });

  it("groups consecutive function calls with the same title into a quiet group", () => {
    const call1 = call(1);
    const call2 = { ...call(2), id: "call-item-2", payload: { ...call(1).payload, call_id: "call-2" } };
    const call3 = { ...call(3), id: "call-item-3", payload: { ...call(1).payload, call_id: "call-3" } };

    renderTimeline([call1, call2, call3]);

    expect(screen.getByText("读取订单结构")).toBeTruthy();
    expect(screen.getByText(/3 次调用/)).toBeTruthy();
    expect(screen.queryByText(/2 次调用/)).toBeNull();
  });

  it("keeps an in-progress tool compact while its live status stays visible", () => {
    const runningCall = call(1);
    runningCall.status = "in_progress";
    const { container } = renderTimeline([runningCall], { status: "running" });

    expect(screen.getByRole("button", { name: /读取订单结构/ }).getAttribute("aria-expanded")).toBe("false");
    // Live state is the spinner glyph itself, not a word.
    expect(container.querySelector(".animate-spin")).toBeTruthy();
    expect(screen.queryByText("运行中")).toBeNull();
  });

  it("keeps an opened activity group stable as calls arrive and preserves commentary barriers", () => {
    const first = call(1);
    const second = { ...call(2), id: "call-item-2", payload: { ...call(2).payload, call_id: "call-2", presentation: { ...call(2).payload.presentation, title: "执行检查" } } };
    const third = { ...call(4), id: "call-item-3", payload: { ...call(4).payload, call_id: "call-3" } };
    const view = renderTimeline([first]);
    const trigger = screen.getByRole("button", { name: /读取订单结构/ });
    fireEvent.click(trigger);
    view.rerender(<AgentTimeline run={run()} items={[first, second, assistant("检查结果已取得。", "commentary", 3), third]} artifacts={[]} />);
    expect(screen.getByRole("button", { name: /工作记录/ }).isSameNode(trigger)).toBe(true);
    expect(trigger.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByRole("button", { name: /^读取订单结构/ }).getAttribute("aria-expanded")).toBe("false");
    expect(screen.getByText("检查结果已取得。").closest("[data-phase]")?.getAttribute("data-phase")).toBe("commentary");
  });

  it("shows steering adoption only after the durable input receipt changes", () => {
    const message = user("也检查退款", 1);
    message.payload.delivery = { input_id: "input-steer", mode: "steer", status: "admitted" };
    const view = renderTimeline([message]);
    expect(screen.getByText("补充已提交 · 等待采用")).toBeTruthy();
    expect(screen.queryByText("已纳入后续处理")).toBeNull();
    view.rerender(<AgentTimeline run={run()} items={[{ ...message, revision: 2, payload: { ...message.payload, delivery: { ...message.payload.delivery, status: "consumed" } } }]} artifacts={[]} />);
    expect(screen.getByText("已纳入后续处理")).toBeTruthy();
  });

  it("preserves an explicitly opened tool when a real output settles it", () => {
    const item = { ...call(1), status: "in_progress" as const };
    const view = renderTimeline([item], { status: "running" });
    expect(screen.queryByText("schema_describe_table")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /读取订单结构/ }));
    expect(screen.getByText("schema_describe_table")).toBeTruthy();
    view.rerender(<AgentTimeline run={run()} items={[{ ...item, status: "completed" }, output(2)]} artifacts={[]} />);
    expect(screen.getByRole("button", { name: /读取订单结构/ }).getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByText("已读取 12 个字段")).toBeTruthy();
  });

  it("renders a registered namespaced capability artifact in the conversation", () => {
    useDlcStore.getState().setProjectionResult("snapshot-1", {}, {
      connectors: [],
      dockViews: [],
      artifactViews: [{
        id: "dbfox.music.score",
        title: "乐谱",
        surfaces: ["inline", "workspace"],
        artifactTypes: [{ type: "dbfox.music.score_revision", schemaVersions: [1] }],
        parsePayload: (value) => value,
        render: (artifact) => <p>乐谱工件：{artifact.title}</p>,
      }],
    });
    const artifact: ConversationArtifact = {
      id: "score-artifact-1",
      session_id: "session-1",
      run_id: "run-1",
      version: 1,
      schema_version: 1,
      type: "dbfox.music.score_revision",
      title: "Warm Light",
      status: "completed",
      visibility: "primary",
      payload: { message: "score" },
      resource_refs: [],
      provenance: {},
      relations: [],
    };

    const onSelectArtifact = vi.fn();
    renderTimeline([], {}, [artifact], onSelectArtifact);

    expect(screen.getByText("乐谱工件：Warm Light")).toBeTruthy();
    const preview = screen.getByRole("button", { name: /预览.*：Warm Light/ });
    expect(preview.getAttribute("aria-expanded")).toBe("true");

    fireEvent.click(preview);
    expect(preview.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByText("乐谱工件：Warm Light")).toBeNull();
    expect(onSelectArtifact).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Warm Light" }));
    expect(onSelectArtifact).toHaveBeenCalledWith(artifact.id);
    expect(preview.getAttribute("aria-expanded")).toBe("false");

    fireEvent.click(preview);
    expect(screen.getByText("乐谱工件：Warm Light")).toBeTruthy();
  });

  it("renders an embedded Artifact in the answer and omits the automatic duplicate", () => {
    useDlcStore.getState().setProjectionResult("snapshot-embed", {}, {
      connectors: [],
      dockViews: [],
      artifactViews: [{
        id: "dbfox.music.score",
        title: "乐谱",
        surfaces: ["inline", "workspace"],
        artifactTypes: [{ type: "dbfox.music.score_revision", schemaVersions: [1] }],
        parsePayload: (value) => value,
        render: (artifact) => <p>嵌入乐谱：{artifact.title}</p>,
      }],
    });
    const artifact: ConversationArtifact = {
      id: "artifact_score_1",
      session_id: "session-1",
      run_id: "run-1",
      version: 1,
      schema_version: 1,
      type: "dbfox.music.score_revision",
      title: "Warm Light",
      summary: null,
      payload: { scoreId: "score-1" },
      payload_ref: null,
      visibility: "primary",
      status: "completed",
      resource_refs: [],
      provenance: {},
      relations: [],
    };
    const answer = assistant(
      "先解释。\n\n{{artifact:artifact_score_1}}\n\n再总结。",
      "final_answer",
      1,
    );
    answer.payload.artifact_refs = [{ artifact_id: artifact.id }];

    renderTimeline([answer], { status: "completed" }, [artifact]);

    expect(screen.getByText("先解释。")).toBeTruthy();
    expect(screen.getByText("再总结。")).toBeTruthy();
    expect(screen.getAllByText("嵌入乐谱：Warm Light")).toHaveLength(1);
  });
});

function renderTimeline(
  items: ConversationRunItem[],
  runOverride: Partial<ConversationRun> = {},
  artifacts: ConversationArtifact[] = [],
  onSelectArtifact = vi.fn(),
) {
  return render(
    <AgentTimeline
      run={{ ...run(), ...runOverride }}
      items={items}
      artifacts={artifacts}
      onOpenSqlConsole={vi.fn()}
      onSelectArtifact={onSelectArtifact}
    />,
  );
}

function resultArtifact(id: string): ConversationArtifact {
  return {
    id,
    session_id: "session-1",
    run_id: "run-1",
    turn_id: "turn-1",
    version: 1,
    type: "dbfox.data.result_view",
    title: `查询结果 ${id}`,
    status: "completed",
    visibility: "primary",
    payload: {
      sourceSqlArtifactId: "sql-1",
      queryFingerprint: "fingerprint",
      datasourceGeneration: 1,
      columns: ["total"],
      rowCount: 1,
      returnedRows: 1,
      latencyMs: 1,
      executedAt: "2026-08-14T00:00:00Z",
      truncated: false,
    },
    provenance: {},
    relations: [],
  };
}

function planItem(artifactId: string): PlanItem {
  return {
    ...base,
    id: "plan-1",
    type: "plan",
    sequence: 1,
    status: "completed",
    payload: {
      objective: "核对订单异常",
      steps: [{
        id: "step-1",
        title: "核对查询结果",
        status: "completed",
        evidence_required: true,
        artifact_ids: [artifactId],
      }],
    },
  };
}

function run(): ConversationRun {
  return {
    id: "run-1",
    session_id: "session-1",
    input_id: "input-1",
    session_sequence: 1,
    user_message_id: "user-1",
    question: "检查订单",
    status: "completed",
    version: 3,
    cancel_requested: false,
    result: {},
    error: null,
  };
}

function user(content: string, sequence: number): UserMessageItem {
  return {
    ...base,
    id: "user-1",
    type: "message",
    sequence,
    status: "completed",
    payload: {
      role: "user",
      content,
      evidence: [],
      artifact_refs: [],
      limitation_codes: [],
    },
  };
}

function assistant(
  content: string,
  phase: "commentary" | "final_answer" | null,
  sequence: number,
  turnId = "turn-1",
): AssistantMessageItem {
  return {
    ...base,
    id: `message-${sequence}`,
    turn_id: turnId,
    type: "message",
    sequence,
    status: "completed",
    payload: {
      role: "assistant",
      phase,
      content,
      evidence: [],
      artifact_refs: [],
      limitation_codes: [],
      completion_disposition: phase === "final_answer" ? "complete" : null,
    },
  };
}

function call(sequence: number): FunctionCallItem {
  return {
    ...base,
    id: "call-item-1",
    type: "function_call",
    sequence,
    status: "completed",
    payload: {
      call_id: "call-1",
      name: "schema_describe_table",
      tool_version: "1",
      presentation: {
        title: "读取订单结构",
        category: "explore",
        visibility: "summary",
        progress: "indeterminate",
      },
      arguments: { table_name: "orders" },
      attempt: 1,
    },
  };
}

function output(sequence: number): FunctionCallOutputItem {
  return {
    ...base,
    id: "output-1",
    type: "function_call_output",
    sequence,
    status: "completed",
    payload: {
      call_id: "call-1",
      output: "{\"status\":\"succeeded\"}",
      summary: "已读取 12 个字段",
      artifact_refs: [],
    },
  };
}
