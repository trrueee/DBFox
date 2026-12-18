import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom/vitest";
import { describe, expect, it, vi } from "vitest";
import { ExecutionLogView } from "../ExecutionLogView";
import type { JobPage } from "../../../lib/api/generated/types.gen";

const running: JobPage = {
  job: {
    id: "job_00000000000000000000000000000000", run_id: "run-1", state: "running", reason: null,
    executable: "C:/Python/python.exe", argv: ["python", "-u", "server.py"], shell_script: null,
    cwd: "D:/Project", lifetime: "background", interactive: false, stdin_open: false, timeout_seconds: 300,
    root_exit_code: null, active_processes: 2, output_finalized: false,
    first_cursor: 1, last_cursor: 1, retained_bytes: 12, duration_ms: 250,
  },
  chunks: [{ cursor: 1, stream: "stdout", text: "server ready\n" }],
  next_cursor: 1, cursor_expired: false, has_more: false,
};

describe("Execution log Dock projection", () => {
  it("shows retained output without offering a process action", async () => {
    const read = vi.fn().mockResolvedValue({
      ...running, job: { ...running.job, state: "interrupted", active_processes: null },
    });
    render(<ExecutionLogView read={read} />);
    expect(await screen.findByText("server ready")).toBeVisible();
    expect(screen.queryByRole("button", {name: "停止"})).toBeNull();
  });

  it("recovers a failed read and aborts requests when the Dock unmounts", async () => {
    const read = vi.fn()
      .mockRejectedValueOnce(new Error("暂时不可用"))
      .mockResolvedValueOnce(running)
      .mockResolvedValue({ ...running, chunks: [] });
    const { unmount } = render(<ExecutionLogView read={read} />);
    fireEvent.click(await screen.findByRole("button", { name: "重试" }));
    await waitFor(() => expect(screen.getByText("server ready")).toBeVisible());
    const requestSignal: AbortSignal = read.mock.lastCall?.[2];
    unmount();
    expect(requestSignal.aborted).toBe(true);
  });
});
