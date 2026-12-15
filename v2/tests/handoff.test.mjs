import assert from "node:assert/strict";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { DefaultResourceLoader, SettingsManager } from "@earendil-works/pi-coding-agent";
import { z } from "zod";
import { filtersFor, sourceIds, surfaceSchema, validateBindings } from "../src/surfaces/index.ts";

test("Pi discovers the commerce package without private settings, models or DBFox services", async () => {
  const root = fileURLToPath(new URL("../", import.meta.url));
  const loader = new DefaultResourceLoader({
    cwd: root, agentDir: root, settingsManager: SettingsManager.inMemory(),
    noSkills: true, noExtensions: true, noContextFiles: true, noThemes: true, noPromptTemplates: true,
    additionalExtensionPaths: [root],
  });
  await loader.reload();
  const { skills, diagnostics } = loader.getSkills();
  assert.deepEqual(diagnostics, []);
  const visible = skills.filter(s => !s.disableModelInvocation).map(s => s.name);
  for (const name of ["analysis", "diagnostics", "modeling", "quality", "review"]) {
    assert.ok(visible.includes("commerce-" + name), name);
  }
});

test("application drafts bind to actual fields and source versions", () => {
  const sales = "result_" + "a".repeat(32);
  const visits = "result_" + "b".repeat(32);
  const region = { name: "region", type: "VARCHAR" };
  const spec = surfaceSchema.parse({
    title: "区域对比",
    blocks: [
      { id: "area", type: "filter", title: "区域", source: sales, field: "region", selected: [1] },
      { id: "amount", type: "metric", title: "销售额", source: sales, field: "sales", aggregate: "sum" },
      { id: "detail", type: "table", title: "访问明细", source: visits, fields: ["region"], where: ["area"] },
    ],
  });
  const pages = [
    { id: sales, columns: [region, { name: "sales", type: "DECIMAL(18,2)" }], total: 50, offset: 0, rows: [] },
    { id: visits, columns: [region], total: 21, offset: 0, rows: [] },
  ];
  assert.deepEqual(sourceIds(spec), [sales, visits]);
  assert.deepEqual(filtersFor(spec.blocks[2], [spec.blocks[0]]), [spec.blocks[0]]);
  validateBindings(spec, pages);
  assert.throws(() => validateBindings(spec, pages.slice(0, 1)), /unique column/);
  assert.throws(() => validateBindings(spec, [{ ...pages[0], total: 0 }, pages[1]]), /outside/);
  assert.throws(() => validateBindings(spec, [pages[0], { ...pages[1], columns: [{ ...region, type: "DATE" }] }]), /matching/);
  assert.equal(z.toJSONSchema(surfaceSchema).type, "object");
  assert.equal(surfaceSchema.safeParse({ ...spec, script: "unused" }).success, false);
});
