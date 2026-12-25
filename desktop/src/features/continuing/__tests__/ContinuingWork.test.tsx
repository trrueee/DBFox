import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ContinuingWork } from "../ContinuingWork";

const decide = vi.hoisted(() => vi.fn());
vi.mock("../../../lib/api/generated/sdk.gen", () => ({
  piTaskDecision: decide,
  piTasks: async () => ({ data: [{
    id: "scheduled", session: "s", revision: 7, status: "blocked", origin_status: "completed",
    notice: "等待确认", review: "SELECT 1 AS ready", project_name: "研究", model: "local",
    resources: [["dbfox.data.database","source","1"]],
    plan: { goal: "核对新数据", repeat: "daily", files: [], folder: null },
  }] }),
}));
vi.mock("../../../stores/workspaceStore", () => ({
  selectActiveConversationId: vi.fn(), useWorkspaceStore: () => null,
}));
vi.mock("../../../stores/conversationStore", () => ({ useConversationStore: {} }));

afterEach(cleanup);

it("shows the validated query before granting the displayed revision", async () => {
  const client = new QueryClient();
  render(<QueryClientProvider client={client}><ContinuingWork /></QueryClientProvider>);
  fireEvent.click(screen.getByRole("button", { name: /持续任务/ }));
  expect(await screen.findByText("SELECT 1 AS ready")).toBeTruthy();
  expect(screen.queryByText(/目录文件名变化/)).toBeNull();
  expect(decide).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "批准查询并恢复" }));
  await waitFor(() => expect(decide).toHaveBeenCalledWith({
    path: { task_id: "scheduled" }, body: { action: "start", revision: 7 }, throwOnError: true,
  }));
});
