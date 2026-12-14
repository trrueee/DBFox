import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { ArtifactViewHost } from "../../workspace/artifacts/ArtifactViewHost";
import { agentApi } from "../../../lib/api/agent";

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

const report = {
  status: "ready", request: { metric_label: "销售目标", currency: "CNY", period_start: "2026-10-01", period_end_exclusive: "2026-11-01" },
  totals: { comparable_actual: "80.40", comparable_target: "200.00", comparable_gap: "-119.60", attainment_percent: "40.20", comparable_groups: 2, total_groups: 2 },
  issues: [], sources: [{ artifact_id: "actual", title: "实际来源", read_id: "read-1", read_at: "2026-11-23T00:00:00Z", consistency: "live_reexecution" },
    { artifact_id: "target", title: "目标来源", read_id: "read-2", read_at: "2026-11-23T00:00:01Z", consistency: "live_reexecution" }],
  findings: [{ dimension: "商品 A", status: "comparable", actual: "80.40", target: "200.00", shortfall: "119.60", attainment_percent: "40.20" }],
  omitted_groups: 0, limitations: ["差异不证明因果关系。"],
};

describe("historical target comparison in the product host", () => {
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

  it("shows a blocked report without displaying a monetary result", async () => {
    vi.spyOn(agentApi, "listArtifactRepresentations").mockResolvedValue([]);
    render(<ArtifactViewHost surface="workspace" onToast={vi.fn()}
      artifact={{ id: "blocked", type: "dbfox.ecommerce.target_comparison",
        schema_version: 1, title: "旧版目标比较", payload: {
          ...report, status: "blocked", totals: null, findings: [], issues: [{ message: "金额缺失，需要核对。" }],
        } }} />);
    expect(await screen.findByText("需核对数据")).toBeTruthy();
    expect(screen.getByText("金额缺失，需要核对。")).toBeTruthy();
    expect(screen.queryByText("-119.60")).toBeNull();
  });
});
