import { describe, expect, it } from "vitest";
import { comparisonNotes, type Report } from "../flow";

const report: Report = {
  id: "new", flow: "shop", actor: "pi", started: "2026-12-31", planned: 1, revision: "v2",
  results: [{ id: "audit", status: "success", inputs: ["totals"], rows: 0, warnings: [], ms: 1 }],
};

describe("Flow comparison", () => {
  it("does not infer a correction from success or a missing check", () => {
    expect(comparisonNotes(report)).toEqual([]);
    const comparison = {
      base_run: "old", changed_nodes: ["audit"], previous_errors: { audit: "FLOW_VIOLATIONS" },
      unchanged_checks_now_empty: [],
    };
    expect(comparisonNotes({ ...report, comparison }).join(" ")).toContain("原检查仍待复核");
    expect(comparisonNotes({ ...report, comparison, results: [] }).join(" ")).toContain("本次未执行");
  });

  it("identifies the edited upstream node separately from a repeated check", () => {
    const notes = comparisonNotes({ ...report, comparison: {
      base_run: "old", changed_nodes: ["totals"], previous_errors: { audit: "FLOW_VIOLATIONS" },
      unchanged_checks_now_empty: ["audit"],
    } });
    expect(notes[0]).toContain("totals");
    expect(notes[1]).toContain("原检查本次返回零行");
    expect(notes[1]).toContain("数据覆盖范围");
  });
});
