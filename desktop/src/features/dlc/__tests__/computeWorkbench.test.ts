import React from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import productFrontend from "virtual:dbfox-product-frontends";
import { createStagedExtensionHost, initExtensionHostGlobalSdk } from "../extensionHost";

afterEach(cleanup);
it("opens the registered workbench and binds exactly the snapshots the analyst selected", async () => {
  initExtensionHostGlobalSdk();
  vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
  const projectId = "project";
  const sessionId = "conversation";
  const ctx = { activeProjectId: projectId, activeConversationId: sessionId, workbenchScopeId: "frontend-scope",
    onAsk: vi.fn(), showToast: vi.fn() };
  const ids = ["order-id", "stock-id"];
  const catalog = ids.map((database_id, index) => ({
    database_id, resource_version: "version-" + index, name: index === 0 ? "订单" : "库存",
    row_count: 3, columns: [{ name: "sku" }], column_count: 1, has_program: false,
  }));
  const openDockTab = vi.fn();
  let computed: unknown;
  const staged = createStagedExtensionHost("dbfox.data", {
    openDockTab,
    invokeOperation: async <T,>(_id: string, operation: string, input: unknown, scope?: { sessionId?: string, projectId?: string }) => {
      if (operation === "profiles.list") return { profiles: [] } as T;
      expect(scope).toMatchObject({ projectId, sessionId });
      switch (operation) {
        case "datasets.list": return { datasets: catalog, capture_sources: [] } as T;
        case "datasets.compute": {
          computed = input;
          return { project_id: projectId, session_id: sessionId, run_id: "run", snapshot_artifact_id: "persisted",
            row_count: 2, messages: [] } as T;
        }
        default: throw new Error(operation);
      }
    },
  });
  await productFrontend.get("dbfox.data")!().then(module => module.register?.(staged.host));
  const docks = staged.getContributions().dockViews;
  const explorer = docks.find(d => d.viewType === "dbfox.data.explorer")!;
  const pane = render(React.createElement(React.Fragment, null, explorer.render({
    viewType: explorer.viewType, viewKey: "explorer", title: "数据库", closeable: true, projectId,
  }, ctx)));
  fireEvent.click(await screen.findByRole("button", { name: "数据计算" }));
  const opened = openDockTab.mock.calls.at(-1)![0];
  const compute = docks.find(d => d.viewType === opened.viewType)!;
  expect(compute.isVisible(opened, { ...ctx, activeConversationId: "other" })).toBe(false);
  pane.rerender(React.createElement(React.Fragment, null, compute.render(opened, ctx)));
  const run = await screen.findByRole("button", { name: "运行并保存结果" }) as HTMLButtonElement;
  expect(run.disabled).toBe(true);
  fireEvent.click(await screen.findByRole("checkbox", { name: "订单 · 3 行" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "库存 · 3 行" }));
  const program = "SELECT a.sku FROM input_1 a JOIN input_2 b USING(sku)";
  fireEvent.change(screen.getByLabelText("只读计算 SQL"), { target: { value: program } });
  fireEvent.click(run);
  await waitFor(() => expect(computed).toEqual({ language: "sql", program, inputs: ids.map((database_id, i) => ({
    database_id, resource_version: "version-" + i, alias: "input_" + (i + 1),
  })) }));
  expect(await screen.findByText("已保存 2 行")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "加入对话" }));
  expect(ctx.onAsk).toHaveBeenCalledWith({ label: "计算结果快照", artifactId: "persisted" });
  vi.unstubAllGlobals();
});


it("requires explicit consent to import an external result after re-opening the panel", async () => {
  initExtensionHostGlobalSdk();
  const projectId = "python-project";
  const sessionId = "python-conversation";
  const exchangeId = "py_" + "a".repeat(32);
  const ctx = { activeProjectId: projectId, activeConversationId: sessionId, workbenchScopeId: "scp",
    onAsk: vi.fn(), showToast: vi.fn() };
  const calls: Array<{ name: string; body: unknown }> = [];
  const staged = createStagedExtensionHost("dbfox.data", {
    openDockTab: vi.fn(),
    invokeOperation: async <T,>(_id: string, name: string, body: unknown, scope?: { sessionId?: string }) => {
      expect(scope?.sessionId).toBe(sessionId);
      calls.push({ name, body });
      if (name === "datasets.list") return { datasets: [], capture_sources: [] } as T;
      if (name === "datasets.python.import") return { row_count: 2 } as T;
      throw new Error("Unexpected operation " + name);
    },
  });
  await productFrontend.get("dbfox.data")!().then(module => module.register?.(staged.host));
  const compute = staged.getContributions().dockViews.find(item => item.viewType === "dbfox.data.compute")!;
  render(React.createElement(React.Fragment, null, compute.render({
    viewType: compute.viewType, viewKey: "manual-import", title: "数据计算", closeable: true, projectId, sessionId,
  }, ctx)));
  fireEvent.click(screen.getByText("Python 手动交换"));
  const send = screen.getByRole("button", { name: "导入为数据集" }) as HTMLButtonElement;
  expect(send.disabled).toBe(true);
  const document = JSON.stringify({ format: "dbfox.python.output.v1", exchange_id: exchangeId });
  fireEvent.change(screen.getByLabelText("选择外部生成的 JSON"), {
    target: { files: [{ size: document.length, text: async () => document }] },
  });
  const consent = await screen.findByLabelText("我审核并接受这份外部结果，执行未经 DBFox 验证");
  expect(send.disabled).toBe(true);
  expect(calls.some(item => item.name === "datasets.python.import")).toBe(false);
  fireEvent.click(consent);
  fireEvent.click(send);
  expect(await screen.findByText("已导入 2 行，可选为后续输入。执行未经验证。")).toBeTruthy();
  expect(calls.find(item => item.name === "datasets.python.import")?.body).toEqual({
    exchange_id: exchangeId, document, accepts_unverified_execution: true,
  });
});

it("opens a frozen plan without running it and explicitly reruns only its original versions", async () => {
  initExtensionHostGlobalSdk();
  const projectId = "analysis-project";
  const sessionId = "analysis-conversation";
  const ctx = { activeProjectId: projectId, activeConversationId: sessionId, workbenchScopeId: "analysis-scope",
    onAsk: vi.fn(), showToast: vi.fn() };
  const plan = { plan_id: "plan_" + "a".repeat(32), title: "库存复核", program: "SELECT a.sku FROM a JOIN b USING(sku)",
    original: { row_count: 3, database_id: "old-result" },
    inputs: [{ alias: "a", resource: { version: "version-a" } }, { alias: "b", resource: { version: "version-b" } }] };
  const calls: Array<{ name: string; body: unknown }> = [];
  const staged = createStagedExtensionHost("dbfox.data", {
    openDockTab: vi.fn(),
    invokeOperation: async <T,>(_id: string, name: string, body: unknown, scope?: { sessionId?: string }) => {
      expect(scope?.sessionId).toBe(sessionId);
      calls.push({ name, body });
      if (name === "datasets.list") return { datasets: [], capture_sources: [] } as T;
      if (name === "datasets.plans.list") return { plans: [plan], next_offset: null } as T;
      if (name === "datasets.plans.open") return { plan, recent_runs: [] } as T;
      if (name === "datasets.plans.rerun") return {
        receipt: { project_id: projectId, session_id: sessionId, row_count: 3, messages: [] },
        outcome: { database_id: "new-result", row_count: 3, captured_values_match: true },
      } as T;
      throw new Error("Unexpected operation " + name);
    },
  });
  await productFrontend.get("dbfox.data")!().then((module) => module.register?.(staged.host));
  const compute = staged.getContributions().dockViews.find((item) => item.viewType === "dbfox.data.compute")!;
  render(React.createElement(React.Fragment, null, compute.render({
    viewType: compute.viewType, viewKey: "plan-open", title: "数据计算", closeable: true, projectId, sessionId,
  }, ctx)));
  fireEvent.click(screen.getByText("验证计划"));
  fireEvent.click(screen.getByRole("button", { name: "打开计划列表" }));
  fireEvent.click(await screen.findByRole("button", { name: "库存复核" }));
  expect(await screen.findByText(plan.program)).toBeTruthy();
  expect(screen.getByText(/原结果.*old-result/)).toBeTruthy();
  expect(calls.some((item) => item.name === "datasets.plans.rerun")).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "按原版本重新运行" }));
  expect(await screen.findByText(/快照值相同/)).toBeTruthy();
  expect(calls.find((item) => item.name === "datasets.plans.rerun")?.body).toEqual({
    plan_id: plan.plan_id, confirm_exact_versions: true,
  });
  expect(screen.getByText(/原结果.*old-result/)).toBeTruthy();
});
