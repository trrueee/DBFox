import { z } from "zod";
import type { DataPage } from "../types.js";

const id = z.string().regex(/^[a-z][a-z0-9_]{0,31}$/).refine(value=>value!=="constructor");
const source = z.string().regex(/^result_[a-f0-9]{32}$/);
const field = z.string().min(1).max(256);
const title = z.string().trim().min(1).max(100);
const row = z.int().min(1).max(10_000);
const aggregate = z.enum(["sum", "mean", "median", "min", "max", "valid", "distinct"]);
const where = z.array(id).max(8).optional();
const unit = z.string().trim().max(16).optional();
const layout = { id, span: z.int().min(1).max(3).optional() };
const bound = { ...layout, title, source, where };
const display = { unit, digits: z.int().min(0).max(12).optional() };
const number = z.number().min(-1e12).max(1e12);
const operand = z.union([id, number]);

const channel = z.strictObject({
  field,
  type: z.enum(["nominal", "ordinal", "quantitative", "temporal"]),
  aggregate: aggregate.optional(),
});
export const surfaceBlock = z.discriminatedUnion("type", [
  z.strictObject({ ...layout, type: z.literal("text"), text: z.string().trim().min(1).max(1800) }),
  z.strictObject({
    ...layout, type: z.literal("filter"), title, source, field,
    mode: z.enum(["select", "multi", "range"]).optional(),
    selected: z.array(row).max(24).optional().describe("Optional one-based representative row positions in the immutable source. Omit to show all."),
  }),
  z.strictObject({
    ...layout, type: z.literal("parameter"), title, min: number, max: number,
    step: number.positive(), value: number, unit,
  }),
  z.strictObject({
    ...bound, type: z.literal("metric"), field, aggregate, ...display,
  }),
  z.strictObject({
    ...layout, type: z.literal("formula"), title, ...display,
    left: operand, op: z.enum(["add", "subtract", "multiply", "divide"]), right: operand,
  }).describe("Use numbers or earlier metric/parameter/formula IDs as operands. Division by zero gives no result."),
  z.strictObject({
    ...bound, type: z.literal("chart"), mark: z.enum(["bar", "line", "area", "point", "circle", "rect", "tick", "boxplot"]),
    x: channel, y: channel, color: channel.optional(), size: channel.optional(),
    link: id.optional().describe("Click an unaggregated category to set this select/multi filter with the same field."),
  }),
  z.strictObject({
    ...bound, type: z.literal("table"), fields: z.array(field).min(1).max(16),
  }),
  z.strictObject({
    ...bound, type:z.literal("vega"), fields:z.array(field).min(1).max(64),
    grammar:z.string().max(32000).describe("Vega-Lite JSON string. Use layer, facet, concat, params, brush and transforms. Omit data and URLs. Only listed fields are provided."),
  }),
  z.strictObject({
    ...bound, type: z.literal("pivot"), rows: field, columns: field, field, aggregate, ...display,
    rowLink: id.optional(), columnLink: id.optional(),
  }),
]);

export type Block = z.infer<typeof surfaceBlock>;
export type FilterBlock = Extract<Block, { type: "filter" }>;
export type ChartBlock = Extract<Block, { type: "chart" }>;
export type Aggregate = z.infer<typeof aggregate>;
type Bound = Extract<Block, { where?: string[] }>;
type SourceBlock = Extract<Block, { source: string }>;

export function links(block: Bound): string[] {
  const ids = block.type === "chart" ? [block.link]
    : block.type === "pivot" ? [block.rowLink, block.columnLink] : [];
  return ids.filter((value): value is string => value !== undefined);
}

/** An overview can drive another view without filtering out its own choices. */
export function filtersFor(block: Bound, filters: FilterBlock[]) {
  const drives = links(block);
  return filters.filter(filter => !drives.includes(filter.id) &&
    (block.where ? block.where.includes(filter.id) : filter.source === block.source));
}

export const surfaceSchema = z.strictObject({
  title,
  subtitle: z.string().trim().max(320).optional(),
  columns: z.int().min(1).max(3).optional(),
  blocks: z.array(surfaceBlock).min(1).max(24),
}).describe(
  "Compose an interactive analysis app. Each source is an immutable result_id. Use exact column names. " +
  "Omit where to apply same-source filters, use [] for an unfiltered view, or list filter IDs to match " +
  "semantically equivalent same-named fields across sources. Range filters take numeric or DATE fields. " +
  "Use parameters and formulas for scenarios. Do not supply rows, URLs, SQL or executable code.",
).superRefine((spec, ctx) => {
  const ids = new Set<string>();
  const values = new Set<string>();
  const sources = new Set<string>();
  const filters = new Map(spec.blocks.flatMap(block => block.type === "filter" ? [[block.id, block] as const] : []));
  const fail = (message: string, index?: number) => ctx.addIssue({
    code: "custom", message, path: index === undefined ? ["blocks"] : ["blocks", index],
  });
  spec.blocks.forEach((block, index) => {
    const error = (message: string) => fail(message, index);
    if (ids.has(block.id)) error("Block IDs must be unique.");
    ids.add(block.id);
    if ((block.span ?? 1) > (spec.columns ?? 2)) error("Block span exceeds the layout width.");
    if ("source" in block) sources.add(block.source);
    if (block.type === "parameter" && (block.min >= block.max || block.value < block.min
      || block.value > block.max || block.step > block.max - block.min || (block.max - block.min) / block.step > 1e6)) {
      error("Use a bounded parameter range, step and initial value.");
    }
    if (block.type === "formula" && [block.left, block.right].some(v => typeof v === "string" && !values.has(v))) {
      error("Formula references must point to earlier metric, parameter or formula blocks.");
    }
    if (block.type === "formula" || block.type === "metric" || block.type === "parameter") values.add(block.id);
    if (block.type === "filter" && block.selected?.length) {
      const n = block.selected.length;
      if (block.mode === "range" ? n !== 2 : new Set(block.selected).size !== n || (block.mode !== "multi" && n > 1)) {
        error("Choose one row for select, two endpoints for range, or distinct rows for multi.");
      }
    }
    if ((block.type === "table" || block.type === "vega") && new Set(block.fields).size !== block.fields.length) error("Duplicate fields.");
    if (block.type === "vega") {
      try { parseGrammar(block.grammar); } catch { error("Use a local Vega-Lite specification with no embedded data, URLs or external bindings."); }
    }
    if (!("source" in block) || block.type === "filter") return;
    const controls = block.where ?? [];
    if (new Set(controls).size !== controls.length || controls.some(key => !filters.has(key))) {
      error("where must reference distinct filter IDs.");
    }
    const checkLink = (key: string | undefined, choices: string[]) => {
      if (!key) return;
      const filter = filters.get(key);
      if (!filter || filter.mode === "range" || !choices.includes(filter.field)) {
        error("Link a select or multi filter to a corresponding category field.");
      }
    };
    if (block.type === "chart") {
      const channels = [block.x, block.y, block.color, block.size].filter(v => v !== undefined);
      if (channels.some(c => c.aggregate && c.type !== "quantitative")) error("Aggregate channels must be quantitative.");
      if (block.size && (!["point", "circle"].includes(block.mark) || block.size.type !== "quantitative")) {
        error("Use a quantitative size channel with point or circle marks.");
      }
      if (block.mark === "boxplot" && (channels.some(c => c.aggregate) ||
        [block.x, block.y].filter(c => c.type === "quantitative").length !== 1)) {
        error("Box plots need raw values and one quantitative axis.");
      }
      checkLink(block.link, channels.filter(c => c.type === "nominal" || c.type === "ordinal").map(c => c.field));
    }
    if (block.type === "pivot") {
      if (block.rows === block.columns) error("Pivot row and column dimensions must differ.");
      checkLink(block.rowLink, [block.rows]);
      checkLink(block.columnLink, [block.columns]);
    }
  });
  if (sources.size > 6 || filters.size > 8) fail("Use up to six sources and eight filters.");
  if (!spec.blocks.some(b => b.type === "metric" || b.type === "table" || b.type === "pivot" ||
      b.type === "chart" || b.type === "vega" || b.type === "formula")) fail("Add at least one analytical output.");
});

export type SurfaceSpec = z.infer<typeof surfaceSchema>;

export function parseGrammar(text:string) {
  const spec = JSON.parse(text, (key,value)=>{
    if (["data","datasets","url","href","element","__proto__","constructor","prototype"].includes(key)
        || (key === "mark" && (value === "image" || value?.type === "image")))
      throw new Error("Only workspace data and local marks are supported");
    return value;
  });
  if (!spec || typeof spec !== "object" || !["mark","layer","facet","concat","hconcat","vconcat","repeat"].some(key=>key in spec))
    throw new Error("Missing Vega-Lite view");
  return spec;
}

export function sourceIds(spec: SurfaceSpec): string[] {
  return [...new Set(spec.blocks.flatMap(block => "source" in block ? [block.source] : []))];
}

export function fieldKind(type: string) {
  const name = type.toUpperCase().trim();
  if (/^(?:U?(?:TINYINT|SMALLINT|INTEGER|BIGINT|HUGEINT|INT|INT[1248]|INT128)|BIGNUM|FLOAT[48]?|REAL|DOUBLE(?: PRECISION)?|(?:DECIMAL|NUMERIC)(?:\(\d+,\s*\d+\))?|NUMBER)$/.test(name)) return "number";
  if (name === "DATE") return "date";
  if (name.startsWith("TIMESTAMP")) return "timestamp";
  return "other";
}

export function requiresNumber(operation: Aggregate) {
  return operation !== "valid" && operation !== "distinct";
}

/** Verify the actual result metadata at publication and again at read time. */
export function validateBindings(spec: SurfaceSpec, pages: DataPage[]): void {
  const byId = new Map(pages.map(page => [page.id, page]));
  if (byId.size !== pages.length) throw new Error("Duplicate result identity.");
  const filters = spec.blocks.filter((block): block is FilterBlock => block.type === "filter");
  function column(block: SourceBlock, name: string) {
    const page = byId.get(block.source);
    const matches = page?.columns.filter(c => c.name === name);
    if (!page || matches?.length !== 1) throw new Error(`Block ${block.id} requires a unique column ${name} in ${block.source}.`);
    return matches[0];
  }
  function numeric(block: SourceBlock, name: string) {
    if (fieldKind(column(block, name).type) !== "number") {
      throw new Error(`Block ${block.id} requires a numeric field. Cast ${name} in the query first.`);
    }
  }
  for (const block of spec.blocks) {
    if (!("source" in block)) continue;
    if (block.type === "filter") {
      const type = fieldKind(column(block, block.field).type);
      if (block.mode === "range" && type !== "number" && type !== "date") throw new Error("Range filters require a number or DATE.");
      const page = byId.get(block.source)!;
      if (block.selected?.some(n => n > page.total)) throw new Error("Filter row lies outside its source.");
      continue;
    }
    if (block.type === "table" || block.type === "vega") block.fields.forEach(name => column(block, name));
    if (block.type === "metric" || block.type === "pivot") {
      if (requiresNumber(block.aggregate)) numeric(block, block.field);
      else column(block, block.field);
      if (block.type === "pivot") {
        column(block, block.rows);
        column(block, block.columns);
      }
    }
    if (block.type === "chart") {
      for (const c of [block.x, block.y, block.color, block.size]) {
        if (!c) continue;
        const kind = fieldKind(column(block, c.field).type);
        if (c.type === "quantitative" && (!c.aggregate || requiresNumber(c.aggregate))) numeric(block, c.field);
        if (c.type === "temporal" && kind !== "date" && kind !== "timestamp") throw new Error("Temporal channels need DATE or TIMESTAMP.");
      }
    }
    for (const filter of filtersFor(block, filters)) {
      const from = column(filter, filter.field).type;
      const to = column(block, filter.field).type;
      if (from !== to && !(fieldKind(from) === "number" && fieldKind(to) === "number")) {
        throw new Error(`Filter ${filter.id} needs matching column types across sources.`);
      }
    }
  }
}
