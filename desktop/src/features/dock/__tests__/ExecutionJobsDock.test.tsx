import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { describe, expect, it, vi } from "vitest";
import { ExecutionJobsDock } from "../ExecutionJobsDock";
import { localExecutionApi } from "../../../lib/api/localExecution";
import type { JobView } from "../../../lib/api/generated/types.gen";

vi.mock("../../../lib/api/localExecution", () => ({ localExecutionApi: { list: vi.fn() } }));

describe("Execution task list", () => {
  it("loads recorded jobs independently when switching from an empty conversation", async () => {
    const job: JobView = {
      id: "job_00000000000000000000000000000001", run_id: "run", state: "exited", reason: null,
      executable: "C:/Python/python.exe", argv: ["python", "server.py"], shell_script: null,
      cwd: "D:/Project", lifetime: "background", interactive: false, stdin_open: false, timeout_seconds: 300,
      root_exit_code: 0, active_processes: 0, output_finalized: true,
      first_cursor: 1, last_cursor: 0, retained_bytes: 0, duration_ms: 1,
    };
    vi.mocked(localExecutionApi.list).mockResolvedValueOnce([]).mockResolvedValue([job]);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const jobs = (id: string) => <QueryClientProvider client={client}><ExecutionJobsDock conversationId={id} /></QueryClientProvider>;
    const { unmount, rerender } = render(jobs("session"));
    try {
      expect(await screen.findByText("暂无本机任务")).toBeTruthy();
      expect(localExecutionApi.list).toHaveBeenCalledTimes(1);
      rerender(jobs("recorded"));
      expect(await screen.findByRole("button", { name: /python server.py/ })).toBeTruthy();
      expect(vi.mocked(localExecutionApi.list).mock.calls.map(([id]) => id)).toEqual(["session", "recorded"]);
      expect(localExecutionApi.list).toHaveBeenCalledTimes(2);
    } finally {
      unmount();
      client.clear();
    }
  });
});
