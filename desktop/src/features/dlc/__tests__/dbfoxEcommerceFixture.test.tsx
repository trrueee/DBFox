import { readFile } from "node:fs/promises";
import { resolve } from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import type { ArtifactViewContext } from "../../../../../sdk/frontend/index";
import { createStagedExtensionHost, initExtensionHostGlobalSdk } from "../extensionHost";
import type { DlcModule } from "../types";
import { ArtifactViewHost } from "../../workspace/artifacts/ArtifactViewHost";
import { agentApi } from "../../../lib/api/agent";

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

async function fixture() {
  initExtensionHostGlobalSdk();
  const reportView = await readFile(resolve(process.cwd(), "../dlcs/dbfox.ecommerce/frontend/report-view.js"), "utf8");
  const source = (await readFile(resolve(process.cwd(), "../dlcs/dbfox.ecommerce/frontend/index.js"), "utf8"))
    .replace('"./report-view.js"', JSON.stringify(`data:text/javascript;base64,${Buffer.from(reportView).toString("base64")}`))
    .replaceAll("import.meta.url", JSON.stringify("https://fixture.invalid/ecommerce/index.js"));
  const module = await import(/* @vite-ignore */ `data:text/javascript;base64,${Buffer.from(source).toString("base64")}`) as DlcModule;
  const invoke = vi.fn();
  const staged = createStagedExtensionHost("dbfox.ecommerce", { invokeOperation: invoke, openDockTab: vi.fn() });
  await module.register?.(staged.host);
  return { staged, invoke };
}

const report = {
  status: "ready", request: { metric_label: "销售目标", currency: "CNY", period_start: "2026-10-01", period_end_exclusive: "2026-11-01" },
  totals: { comparable_actual: "80.40", comparable_target: "200.00", comparable_gap: "-119.60", attainment_percent: "40.20", comparable_groups: 2, total_groups: 2 },
  issues: [], sources: [{ artifact_id: "actual", title: "实际来源", read_id: "read-1", read_at: "2026-11-23T00:00:00Z", consistency: "live_reexecution" },
    { artifact_id: "target", title: "目标来源", read_id: "read-2", read_at: "2026-11-23T00:00:01Z", consistency: "live_reexecution" }],
  findings: [{ dimension: "商品 A", status: "comparable", actual: "80.40", target: "200.00", shortfall: "119.60", attainment_percent: "40.20" }],
  omitted_groups: 0, limitations: ["差异不证明因果关系。"],
};
const context: ArtifactViewContext = { surface: "workspace", onToast: vi.fn(), openArtifact: vi.fn(),
  representations: { available: [], list: vi.fn(), read: vi.fn(), stream: vi.fn() } };

describe("optional domain result presentation", () => {
  it("opens a stored version-one report from the product host without activating the retired extension", async () => {
    const openArtifact = vi.fn();
    const discover = vi.spyOn(agentApi, "listArtifactRepresentations").mockResolvedValue([]);
    render(<ArtifactViewHost surface="workspace" onToast={vi.fn()} openArtifact={openArtifact}
      artifact={{ id: "artifact_old", type: "dbfox.ecommerce.target_comparison",
        schema_version: 1, title: "旧版目标比较", payload: report }} />);

    expect(await screen.findByText("-119.60")).toBeTruthy();
    expect(screen.getByText("商品 A")).toBeTruthy();
    expect(screen.queryByRole("textbox")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "实际 · 实际来源" }));
    expect(openArtifact).toHaveBeenCalledWith({ id: "actual", title: "实际来源" });
    expect(discover).toHaveBeenCalled();
  });

  it("registers only result views without a field-mapping wizard or project entry", async () => {
    const { staged, invoke } = await fixture();
    const contributions = staged.getContributions();
    expect(contributions.connectors).toEqual([]);
    expect(contributions.dockViews).toEqual([]);
    expect(contributions.artifactViews).toHaveLength(1);
    expect(contributions.artifactViews[0].representationTypes).toBeUndefined();
    render(contributions.artifactViews[0].render({ id: "report", type: "dbfox.ecommerce.target_comparison", title: "目标比较" }, report, context));
    expect(screen.getByText("-119.60")).toBeTruthy();
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(invoke).not.toHaveBeenCalled();
  });

  it("opens a canonical source reference when its envelope is not cached", async () => {
    const { staged } = await fixture();
    render(staged.getContributions().artifactViews[0].render({ id: "report", type: "dbfox.ecommerce.target_comparison", title: "目标比较" }, report, context));
    fireEvent.click(screen.getByRole("button", { name: "实际 · 实际来源" }));
    expect(context.openArtifact).toHaveBeenCalledWith({ id: "actual", title: "实际来源" });
  });

  it("shows blocked quality without a successful monetary conclusion", async () => {
    const { staged } = await fixture();
    render(staged.getContributions().artifactViews[0].render({ id: "report", type: "dbfox.ecommerce.target_comparison", title: "目标比较" },
      { ...report, status: "blocked", totals: null, findings: [], issues: [{ message: "金额缺失，需要核对。" }] }, context));
    expect(screen.getByText("需核对数据")).toBeTruthy();
    expect(screen.getByText("金额缺失，需要核对。")).toBeTruthy();
    expect(screen.queryByText("-119.60")).toBeNull();
  });
});
