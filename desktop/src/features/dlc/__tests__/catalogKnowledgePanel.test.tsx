import { readFile } from "node:fs/promises";
import { resolve } from "node:path";
import React from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

afterEach(cleanup);

async function loadPanel() {
  const raw = await readFile(resolve(process.cwd(), "../dlcs/dbfox_data/frontend/knowledge-panel.js"), "utf8");
  const fixture = await import(/* @vite-ignore */ `data:text/javascript;base64,${Buffer.from(raw).toString("base64")}`);
  return fixture.CatalogKnowledgePanel as React.ComponentType<{
    React: typeof React;
    host: { operations: { invoke: (name: string, request: Record<string, unknown>,
      context: { projectId: string }) => Promise<unknown> } };
    projectId: string;
    databaseId: string;
    tableId: string;
    revision: number;
    columns: { column_name: string }[];
    onOpenAsset?: (item: unknown) => void;
  }>;
}

describe("catalog knowledge workbench", () => {
  it("persists a bound draft then confirms only on explicit Agent permission", async () => {
    const Panel = await loadPanel();
    const events: unknown[] = [];
    const invoke = vi.fn(async (name: string, request: Record<string, unknown>) => {
      if (name === "catalog.overview") return { catalog_revision: 2, resource_version: "4:5" };
      if (name === "catalog.methods") return { dictionary: { entities: { campaign: { aliases: ["活动"] } } } };
      if (name === "catalog.knowledge") return { events };
      if (name === "catalog.review") {
        if (request.action === "propose") events.push({
          sequence: 5, term: request.term, revision: 1, status: "candidate", recorded_at: "test",
          definition: request.definition,
        });
        return {};
      }
      throw new Error(`Unexpected ${name}`);
    });
    render(<Panel React={React} host={{ operations: { invoke } }} projectId="proj" databaseId="db"
      tableId="catalog_table_fixture" revision={2} columns={[{ column_name: "campaign_id" }, { column_name: "observed_at" }]} />);
    fireEvent.click(await screen.findByRole("button", { name: "登记口径" }));
    for (const [name, value] of Object.entries({
      业务名: "广告活动", 粒度: "每日一个活动", 含义: "实际投放", 时间口径: "发生日",
      适用条件: "已确认费用", 单位: "分", 来源编号: "manual:1",
    })) fireEvent.change(screen.getByLabelText(name), { target: { value } });
    fireEvent.click(screen.getByRole("button", { name: "添加映射" }));
    fireEvent.change(screen.getByLabelText("业务角色"), { target: { value: "id" } });
    fireEvent.change(screen.getByLabelText("实际字段"), { target: { value: "campaign_id" } });
    fireEvent.click(screen.getByLabelText("键字段"));
    fireEvent.click(screen.getByRole("button", { name: "添加映射" }));
    fireEvent.change(screen.getAllByLabelText("业务角色")[1]!, { target: { value: "time" } });
    fireEvent.change(screen.getAllByLabelText("实际字段")[1]!, { target: { value: "observed_at" } });
    fireEvent.click(screen.getByLabelText("登记结构化分析约束"));
    fireEvent.change(screen.getByLabelText("时间字段角色"), { target: { value: "time" } });
    fireEvent.click(screen.getByLabelText("可分组 id"));
    fireEvent.click(screen.getByLabelText("必保留 id"));
    fireEvent.click(screen.getByRole("button", { name: "保存草稿" }));
    await waitFor(() => expect(invoke).toHaveBeenCalledWith("catalog.review", expect.objectContaining({
      resource_version: "4:5", catalog_revision: 2, action: "propose", expected_revision: 0,
      table_id: "catalog_table_fixture", term: "广告活动",
      definition: expect.objectContaining({
        fields: { id: "campaign_id", time: "observed_at" }, keys: ["campaign_id"],
        analysis: expect.objectContaining({ grain_kind: "event", time_role: "time",
          grouping_roles: ["id"], required_partitions: ["id"] }),
      }),
    }), { projectId: "proj" }));
    const confirm = await screen.findByRole("button", { name: "确认共享" });
    expect((confirm as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByLabelText("允许 Agent 使用此口径"));
    expect((confirm as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(confirm);
    await waitFor(() => expect(invoke).toHaveBeenCalledWith("catalog.review", expect.objectContaining({
      action: "confirm", expected_revision: 1, share_with_agent: true,
    }), { projectId: "proj" }));
  });
  it("browses project-level catalog metadata by entity and opens the bound table", async () => {
    const Panel = await loadPanel();
    const record = {
      database_id: "other-db", database_label: "Stock snapshots", schema_name: "main", table_name: "inventory",
      table_id: "other-table", event: { sequence: 17, term: "可售量", revision: 2,
        definition: { source_id: "rules:1", meaning: "可供货数量", applies_when: "已完成快照",
          analysis: { grain_kind: "snapshot", time_role: "stamp", grouping_roles: ["warehouse"],
            required_partitions: ["warehouse"], measures: { quantity: { method: "sum_at_as_of" } } } } },
    };
    const invoke = vi.fn(async (name: string) => {
      if (name === "catalog.overview") return { catalog_revision: 1, resource_version: "1:1" };
      if (name === "catalog.methods") return { dictionary: { entities: { stock: { aliases: ["库存"] } } } };
      if (name === "catalog.knowledge") return { events: [] };
      if (name === "catalog.domain_portfolio") return { items: [record] };
      throw new Error(`Unexpected ${name}`);
    });
    const onOpenAsset = vi.fn();
    render(<Panel React={React} host={{ operations: { invoke } }} projectId="proj" databaseId="db"
      tableId="tbl" revision={1} columns={[]} onOpenAsset={onOpenAsset} />);
    fireEvent.click(await screen.findByRole("button", { name: "项目已确认口径" }));
    await screen.findByRole("heading", { name: "可售量" });
    fireEvent.change(screen.getByLabelText("筛选业务实体"), { target: { value: "stock" } });
    fireEvent.click(screen.getByLabelText("仅有结构化分析约束"));
    await waitFor(() => expect(invoke).toHaveBeenCalledWith("catalog.domain_portfolio",
      { entities: ["stock"], require_contract: true }, { projectId: "proj" }));
    await screen.findByText("只在同一时点求和");
    fireEvent.click(screen.getByRole("button", { name: "查看对应表" }));
    expect(onOpenAsset).toHaveBeenCalledWith(record);
  });
});
