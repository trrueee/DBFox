import { readFile } from "node:fs/promises";
import { resolve } from "node:path";
import React from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

afterEach(cleanup);

const note = { topic: "测站", kind: "observation", applies_to: "小时报表", statement: "同一小时可能多次上报",
  revision: 2, basis: "按站点和小时分组", recorded_at: "2026-12-19T12:00:00Z" };

async function mount(memory: (typeof note & { note_id?: number; premise_changed?: boolean; depends_on?: number[] })[]) {
  const raw = await readFile(resolve(process.cwd(), "../dlcs/dbfox_data/frontend/knowledge-panel.js"), "utf8");
  const { CatalogKnowledgePanel: Panel } = await import(/* @vite-ignore */ `data:text/javascript;base64,${Buffer.from(raw).toString("base64")}`);
  const invoke = vi.fn().mockResolvedValue({});
  const onChange = vi.fn();
  const view = render(<Panel React={React} host={{ operations: { invoke } }} projectId="project" onChange={onChange}
    detail={{ database_id: "db", table: { id: "tid" }, catalog_revision: 7, resource_version: "1:2", memory }} />);
  return { ...view, invoke, onChange };
}

describe("table memory", () => {
  it("leaves no empty management affordance or discovery requests", async () => {
    const { container, invoke } = await mount([]);
    expect(container.childElementCount).toBe(0);
    expect(invoke).not.toHaveBeenCalled();
  });

  it("distinguishes observations from hypotheses on demand without a form", async () => {
    const { container, invoke } = await mount([note, { ...note, kind: "hypothesis", statement: "可能有重报" }]);
    expect(container.querySelector("details")?.open).toBe(false);
    fireEvent.click(screen.getByText("分析笔记"));
    screen.getByText("AI 观察");
    screen.getByText("AI 推测 · 待验证");
    screen.getByText(note.statement);
    expect(screen.queryByRole("button")).toBeNull();
    expect(invoke).not.toHaveBeenCalled();
  });

  it("shows affected revisions and withdraws only the selected note", async () => {
    const { invoke, onChange } = await mount([{ ...note, note_id: 8, premise_changed: true, depends_on: [3, 4] }]);
    fireEvent.click(screen.getByText("分析笔记"));
    screen.getByText(/依据已变更/);
    screen.getByText(/依赖 #3、#4/);
    fireEvent.click(screen.getByText("撤回笔记"));
    expect(invoke).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("确认撤回"));
    await waitFor(() => expect(onChange).toHaveBeenCalledOnce());
    expect(invoke).toHaveBeenCalledWith("catalog.withdraw_note", { database_id: "db", table_id: "tid",
      resource_version: "1:2", catalog_revision: 7, note_id: 8 }, { projectId: "project" });
  });

  it("keeps withdrawal explicit and bound to the displayed human revision", async () => {
    const { invoke, onChange } = await mount([{ ...note, kind: "confirmed" }]);
    fireEvent.click(screen.getByText("分析笔记"));
    fireEvent.click(screen.getByText("撤回共享"));
    expect(invoke).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("确认撤回"));
    await waitFor(() => expect(onChange).toHaveBeenCalledOnce());
    expect(invoke).toHaveBeenCalledWith("catalog.review", { database_id: "db", table_id: "tid",
      resource_version: "1:2", catalog_revision: 7, term: note.topic, action: "withdraw", expected_revision: 2 },
    { projectId: "project" });
  });
});
