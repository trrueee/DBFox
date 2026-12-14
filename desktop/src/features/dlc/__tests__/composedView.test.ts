import { readFile } from "node:fs/promises";
import { resolve } from "node:path";
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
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
