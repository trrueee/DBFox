import { readFile } from "node:fs/promises";
import { resolve } from "node:path";
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import productFrontend from "virtual:dbfox-product-frontends";
import { createStagedExtensionHost, initExtensionHostGlobalSdk } from "../extensionHost";
import { matchingArtifactViews, productArtifactViews } from "../../workspace/artifacts/artifactViewRegistry";

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

const click = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
const change = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

it("composes, filters without a query, revises and reopens through the production Visualization registry", async () => {
  // Default is a deduplicated capture of test_composed_view. The environment
  // override uses the full responses from a fresh pair of real app processes.
  const file = process.env.DBFOX_SYNTHETIC_REPORT_TRACE ?? resolve(import.meta.dirname, "compose-capture.json");
  const trace = JSON.parse(await readFile(file, "utf8"));
  const first = { ...trace.open, ...trace.first };
  const second = { ...trace.open, ...trace.second };
  const calls: string[] = [];
  const requests: unknown[] = [];
  const replies = [trace.open, first, second, { ...first, head: 2 }];
  initExtensionHostGlobalSdk();
  const owner = "dbfox.visualization";
  const module = await productFrontend.get(owner)!();
  const staged = createStagedExtensionHost(owner, {
    openDockTab: vi.fn(),
    invokeOperation: async <T,>(id: string, name: string, payload: unknown, scope?: {sessionId?: string}) => {
      expect(id).toBe(owner);
      expect(scope?.sessionId).toBe(first.session_id);
      calls.push(name);
      requests.push(payload);
      if (!replies.length) throw new Error("Access no longer available");
      return replies.shift() as T;
    },
  });
  await module.register?.(staged.host);
  const item = { id: first.artifact_id, version: first.artifact_version, type: "dbfox.data.result_view",
    schema_version: 2, session_id: first.session_id, title: "门店明细" };
  const views = [...productArtifactViews(), ...staged.getContributions().artifactViews];
  const available = [{ representation_type: "dbfox.dataframe.v1", version: 1,
    operations: [{ name: "page", result_kind: "json" as const }] }];
  const matches = matchingArtifactViews(item, available, "workspace", views);
  expect(matches[0].title).toBe("表格");
  const view = matches.find(v => v.id === owner + ".compose")!;
  expect(view.surfaces).toEqual(["workspace"]);
  expect(matchingArtifactViews(item, [], "workspace", views)).not.toContain(view);
  expect(matchingArtifactViews({ ...item, type: "dbfox.data.snapshot" }, available, "workspace", views)).toContain(view);
  render(view.render(item, view.parsePayload({}), { surface: "workspace", onToast: vi.fn(),
    representations: { available, list: vi.fn(), read: vi.fn(), stream: vi.fn() } }));
  expect(calls).toEqual([]);
  click("只读重查并打开");
  expect(await screen.findByText("0021")).toBeTruthy();
  change("添加组件", "s4");
  expect(screen.getByText((9007199254740993n * 22n).toLocaleString("zh-CN"))).toBeTruthy();
  click("移除 large · 按整数合计");
  click("移除 day · 非空数");
  change("添加组件", "s2");
  click("前移 cents · 按整数合计");
  expect(screen.getByText("231")).toBeTruthy();
  expect(calls).toEqual(["report.open"]);
  click("保存报告");
  await screen.findByText("22 / 22 行 · v1");
  expect(requests[1]).toMatchObject({ binding: first.binding, expected_head: 0, based_on: 0, design: first.design });
  change("报告名称", "按部门复核");
  change("布局", "1");
  change("筛选字段", "1");
  change("筛选值", "0");
  expect(screen.getByText("121")).toBeTruthy();
  expect(screen.queryByText("0022")).toBeNull();
  click("移除 明细");
  change("添加组件", "note");
  change("用户备注", "金额按分");
  change("添加组件", "bar_0_2");
  click("前移 柱形 · day / cents");
  click("前移 柱形 · day / cents");
  expect(screen.getByRole("figure", { name: "柱形 · day / cents" })).toBeTruthy();
  expect(calls).toHaveLength(2);
  click("保存为新版");
  await screen.findByText("11 / 22 行 · v2");
  expect(requests[2]).toMatchObject({ expected_head: 1, based_on: 1, design: second.design });
  change("查看报告版本", "1");
  await screen.findByText("22 / 22 行 · v1");
  expect(screen.getByText("0022")).toBeTruthy();
  click("恢复为新版");
  expect(await screen.findByRole("alert")).toBeTruthy();
  expect(screen.queryByText("0022")).toBeNull();
  expect(calls).toEqual(["report.open", "report.save", "report.save", "report.open", "report.save"]);
  expect(requests[4]).toMatchObject({ expected_head: 2, based_on: 1, design: first.design });
  await module.deactivate?.();
});

it("saves named filter and dimension views, compares same-source results, then reopens the saved edition", async () => {
  const file = process.env.DBFOX_SYNTHETIC_REPORT_TRACE ?? resolve(import.meta.dirname, "compose-capture.json");
  const trace = JSON.parse(await readFile(file, "utf8"));
  const historical = trace.open;
  const receipt = trace.snapshot?.initial || {
    ...historical, artifact_id: "artifact_saved", catalog: historical.catalog,
    read: { ...historical.read, consistency: "durable_snapshot" },
    filter_groups: historical.read.payload.fields.map((f: { values: unknown[] }) => f.values.map(v => f.values.indexOf(v))),
  };
  const ops: string[] = [];
  const owner = "dbfox.visualization";
  let stored: typeof receipt | null = null;
  let available = true;
  initExtensionHostGlobalSdk();
  const module = await productFrontend.get(owner)!();
  const staged = createStagedExtensionHost(owner, {
    openDockTab: vi.fn(),
    invokeOperation: async <T,>(id: string, name: string, payload: unknown, scope?: { sessionId?: string }) => {
      expect(id).toBe(owner);
      expect(scope?.sessionId).toBe(receipt.session_id);
      ops.push(name);
      if (!available) throw Error("status changed");
      if (name === "report.save") {
        const request = payload as { design: Record<string, unknown>; binding: string };
        expect(request.binding).toBe(receipt.binding);
        expect(JSON.stringify(request.design)).not.toContain("0021");
        stored = { ...receipt, design: request.design, revision: 1, head: 1, saved_read_id: receipt.read.read_id };
      }
      return (stored || receipt) as T;
    },
  });
  await module.register?.(staged.host);
  const artifact = { id: receipt.artifact_id, version: receipt.artifact_version, type: "dbfox.data.snapshot",
    schema_version: 2, session_id: receipt.session_id, title: "同一查询快照" };
  const view = staged.getContributions().artifactViews.find(v => v.id === owner + ".compose")!;
  const context = { surface: "workspace" as const, onToast: vi.fn(),
    representations: { available: [], list: vi.fn(), read: vi.fn(), stream: vi.fn() } };
  const ui = render(view.render(artifact, view.parsePayload({}), context));
  click("核对快照并打开");
  await screen.findByText(/此查询快照的全部 22 行/);
  change("添加组件", "s2");
  fireEvent.click(screen.getByText("维度与视图预设"));
  change("筛选字段", "1");
  change("筛选值", "0");
  fireEvent.click(screen.getByRole("checkbox", { name: "day" }));
  change("预设名称", "东区");
  click("记录当前视图");
  const eastId = (screen.getByRole("combobox", { name: "选择已有预设" }) as HTMLSelectElement).value;
  change("筛选值", "1");
  fireEvent.click(screen.getByRole("checkbox", { name: "day" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "rowkey" }));
  change("预设名称", "西区");
  click("记录当前视图");
  change("选择对比预设", eastId);
  const comparison = () => screen.getByRole("region", { name: "同源视图比较" });
  const current = () => within(comparison()).getByRole("region", { name: "当前视图" });
  const east = () => within(comparison()).getByRole("region", { name: "东区" });
  expect(within(current()).getByText("110")).toBeTruthy();
  expect(within(east()).getByText("121")).toBeTruthy();
  expect(within(current()).queryByRole("columnheader", { name: "rowkey" })).toBeNull();
  expect(within(east()).getByRole("columnheader", { name: "rowkey" })).toBeTruthy();
  expect(ops).toEqual(["report.open"]);
  click("保存报告");
  await screen.findByText("11 / 22 行 · v1");
  ui.unmount();
  const reopened = render(view.render(artifact, view.parsePayload({}), context));
  click("核对快照并打开");
  await screen.findByRole("region", { name: "同源视图比较" });
  expect(within(current()).getByText("110")).toBeTruthy();
  expect(within(east()).getByText("121")).toBeTruthy();
  expect(ops).toEqual(["report.open", "report.save", "report.open"]);
  reopened.unmount();
  available = false;
  render(view.render(artifact, view.parsePayload({}), context));
  click("核对快照并打开");
  expect((await screen.findByRole("alert")).textContent).toContain("未展示旧数据");
  expect(screen.queryByRole("table")).toBeNull();
  await module.deactivate?.();
});
