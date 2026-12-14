import { z } from "zod";

const id = z.string().regex(/^[a-z][a-z0-9_]{0,31}$/);
const field = z.string().min(1).max(96).refine(v => !["__proto__", "prototype", "constructor"].includes(v));
const title = z.string().trim().min(1).max(96);
const source = z.union([z.int().min(1).max(64), z.string().max(128).regex(/^artifact_[A-Za-z0-9_-]+$/)]);
const header = z.strictObject({
  surface: id, title, source, version: z.int().positive(), columns: z.union([z.literal(1), z.literal(2)]),
});
const node = z.discriminatedUnion("type", [
  z.strictObject({ type: z.literal("text"), id, text: z.string().min(1).max(300) }),
  z.strictObject({ type: z.literal("select"), id, title, field }),
  z.strictObject({ type: z.literal("count"), id, title, where: id.nullish() }),
  z.strictObject({ type: z.literal("table"), id, title, fields: z.array(field).min(1).max(8), where: id.nullish() }),
  z.strictObject({ type: z.literal("bars"), id, title, field, where: id.nullish() }),
]);
const entry = z.union([
  z.strictObject({ put: node }),
  z.strictObject({ remove: id }),
]);
export type GeneratedNode = z.infer<typeof node>;
export type Surface = z.infer<typeof header> & { nodes: GeneratedNode[]; fields: string[] };
export const MAX_SURFACE_TEXT = 8_192;

export function parseSurface(raw: string, streaming = false): Surface | null {
  if (raw.length > MAX_SURFACE_TEXT) return null;
  const lines = raw.split(/\r?\n/);
  if (streaming) lines.pop(); // Only a newline commits a streaming frame.
  else if (lines.at(-1) === "") lines.pop();
  if (!lines.length || lines.length > 31) return null;
  try {
    const spec = header.parse(JSON.parse(lines[0]));
    const nodes = new Map<string, GeneratedNode>();
    for (const line of lines.slice(1)) {
      const op = entry.parse(JSON.parse(line));
      if ("put" in op) nodes.set(op.put.id, op.put);
      else if (!nodes.delete(op.remove)) return null;
      if (nodes.size > 12) return null;
    }
    const values = Array.from(nodes.values());
    const fields = new Set<string>();
    for (const item of values) {
      if ("field" in item) fields.add(item.field);
      if (item.type === "table") {
        if (new Set(item.fields).size !== item.fields.length) return null;
        item.fields.forEach(f => fields.add(f));
      }
      if ("where" in item && item.where && nodes.get(item.where)?.type !== "select" && !streaming) return null;
    }
    if (fields.size > 12 || !values.length) return null;
    return { ...spec, nodes: values, fields: [...fields] };
  } catch { return null; }
}

export function parseSavedSurface(payload: unknown): Surface | null {
  const parsed = header.extend({ source: z.string(), nodes: z.array(node).min(1).max(12) }).strict().safeParse(payload);
  if (!parsed.success) return null;
  const { nodes, ...first } = parsed.data;
  if (new Set(nodes.map(n => n.id)).size !== nodes.length) return null;
  return parseSurface([JSON.stringify(first), ...nodes.map(put => JSON.stringify({ put }))].join("\n"));
}
