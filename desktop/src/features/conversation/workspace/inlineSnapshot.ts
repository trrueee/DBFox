import { z } from "zod";
import { agentApi } from "../../../lib/api/agent";
import { DATAFRAME_REPRESENTATION_TYPE, parseDataFrameRead } from "../../../lib/api/representation";
import type { DataFrameFilter, DataFrameSort } from "../../../lib/api/representation";
import type { AssistantMessageItem, ConversationArtifact } from "../../../types/conversation";

// Closed tuples: component, one-based citation, Artifact version, field(s).
// No paths, actions, expressions, data literals or provider parameters.
const index = z.int().positive();
const field = z.string().max(96).regex(/^[\p{L}_][\p{L}\p{N}_ -]*$/u);
const schema = z.union([
  z.tuple([z.literal("counts"), index, index, field]),
  z.tuple([z.literal("rows"), index, index, field, field]),
]);

export const PAGE_SIZE = 20;

export function bindSnapshot(text: string, item: AssistantMessageItem, artifacts: ConversationArtifact[]) {
  const { payload } = item;
  if (item.status !== "completed" || payload.completion_disposition !== "complete"
    || payload.phase === "commentary" || payload.role !== "assistant" || text.length > 512) return null;
  let raw: unknown;
  try { raw = JSON.parse(text); } catch { return null; }
  const parsed = schema.safeParse(raw);
  if (!parsed.success) return null;
  const [mode, citation, version, group, value] = parsed.data;
  const bound = bindCitedSnapshot(citation, version, item, artifacts);
  if (!bound || !bound.columns.includes(group) || group === value || (value && !bound.columns.includes(value))) return null;
  return { ...bound, mode, group, value, citation, key: JSON.stringify([
    bound.key, item.run_id, item.id, item.revision, payload.evidence[citation - 1]?.id, parsed.data,
  ]) };
}

export function bindArtifactSnapshot(a: {
  id: string;
  session_id?: string;
  version?: number;
  status?: string;
  visibility?: string;
  schema_version?: number;
  resource_refs?: readonly { id: string; kind: string; version?: unknown }[];
  payload?: unknown;
}, version: number) {
  if (!a.session_id || !/^artifact_[A-Za-z0-9_-]+$/.test(a.id) || a.version !== version
    || a.status !== "completed" || a.visibility !== "primary" || a.schema_version !== 2
    || !a.payload || typeof a.payload !== "object" || Array.isArray(a.payload)) return null;
  const payload = a.payload as Record<string, unknown>;
  // Accept only a materialized query snapshot, never a live Result or a sample.
  // Read the identity and column manifest only; no payload rows are displayed.
  const { queryFingerprint, datasourceGeneration, columns, capturedAt, rowCount, sha256 } = payload;
  const ref = a.resource_refs?.[0];
  if (payload.backend !== "duckdb_dataset" || payload.evidenceKind !== "query_snapshot"
    || payload.truncated || payload.redacted
    || typeof sha256 !== "string" || !/^[a-f0-9]{64}$/.test(sha256)
    || typeof queryFingerprint !== "string" || !queryFingerprint || typeof capturedAt !== "string" || !capturedAt
    || !ref?.id || !ref.kind || a.resource_refs?.length !== 1 || !("version" in ref)
    || !["string", "number"].includes(typeof ref.version) || ref.version === "" || ref.version !== datasourceGeneration
    || typeof rowCount !== "number" || !Number.isSafeInteger(rowCount) || rowCount < 0
    || !Array.isArray(columns) || columns.length > 256 || new Set(columns).size !== columns.length
    || columns.some(name => typeof name !== "string" || !name || name.length > 256)
    ) return null;
  return {
    id: a.id, session: a.session_id, version, rowCount, columns: columns as string[],
    sourceVersion: String(ref.version), queryFingerprint, capturedAt,
    key: JSON.stringify([a.session_id, a.id, version, ref.kind, ref.id, ref.version,
      sha256, queryFingerprint, capturedAt, columns, rowCount]),
  };
}

export type SnapshotBinding = NonNullable<ReturnType<typeof bindSnapshot>>;

export type ArtifactSnapshotBinding = NonNullable<ReturnType<typeof bindArtifactSnapshot>>;

export async function readSnapshotFields(binding: ArtifactSnapshotBinding, fields: readonly string[], signal: AbortSignal) {
  return (await readSnapshotPage(binding, fields, signal, 1)).rows;
}

export async function readSnapshotPage(binding: ArtifactSnapshotBinding, fields: readonly string[], signal: AbortSignal,
  pageNumber: number, filters: DataFrameFilter[] = [], sort: DataFrameSort[] = [], pageSize = PAGE_SIZE) {
  const { id, session, rowCount, columns } = binding;
  const offset = (pageNumber - 1) * pageSize;
  if (!Number.isSafeInteger(pageNumber) || pageNumber < 1 || offset >= Math.max(1, rowCount)) throw Error("Invalid page");
  if (fields.length > 12 || fields.some(field => !columns.includes(field))) throw Error("Unavailable field");
  if ([...filters, ...sort].some(f => !fields.includes(f.field))) throw Error("Unbound field");
  const descriptors = await agentApi.listArtifactRepresentations(id, signal, session);
  signal.throwIfAborted();
  const frames = descriptors.filter(d => d.representation_type === DATAFRAME_REPRESENTATION_TYPE);
  if (frames.length !== 1 || frames[0].version !== 1) throw Error("Unavailable representation");
  const pages = frames[0].operations.filter(op => op.name === "page");
  if (pages.length !== 1 || pages[0].result_kind !== "json" || pages[0].purpose !== "model_read") {
    throw Error("Unavailable snapshot page");
  }
  const result = await agentApi.readArtifactRepresentation(id, DATAFRAME_REPRESENTATION_TYPE, {
    operation: "page", parameters: { page: pageNumber, page_size: pageSize, count_mode: filters.length ? "exact" : "none",
      ...(filters.length ? { filters } : {}), ...(sort.length ? { sort } : {}) },
  }, signal, session);
  signal.throwIfAborted();
  const frame = parseDataFrameRead(result);
  const { rows, page } = frame;
  const total = filters.length ? page.row_count : rowCount;
  if (total == null || !Number.isSafeInteger(total) || total < 0 || total > rowCount || offset > total) throw Error("Invalid count");
  if (frame.consistency !== "durable_snapshot" || frame.sourceVersion !== binding.sourceVersion
    || frame.sourceFingerprint !== binding.queryFingerprint || frame.originalObservedAt !== binding.capturedAt
    || page.page !== pageNumber || page.page_size !== pageSize || page.source_truncated || frame.warnings.length
    || (page.row_count != null && page.row_count !== total)
    || page.has_next_page !== (total > offset + pageSize) || rows.length !== Math.min(total - offset, pageSize)
    || page.fields.length !== columns.length || page.fields.some((f, i) => f.name !== columns[i])
    || new Set(page.fields.map(f => f.key)).size !== page.fields.length) throw Error("Invalid snapshot read");
  const visible = rows.map(row => Object.fromEntries(fields.map(field => [field, row[field]])));
  const invalidCell = (cell: unknown) => (typeof cell === "string" && cell.length > 512)
    || (typeof cell === "number" && (!Number.isFinite(cell) || (Number.isInteger(cell) && !Number.isSafeInteger(cell))));
  if (visible.some(row => Object.values(row).some(invalidCell))) throw Error("Unsupported cell");
  return { rows: visible, total };
}

export async function readSnapshot(binding: SnapshotBinding, signal: AbortSignal) {
  const { group, value } = binding;
  const rows = await readSnapshotFields(binding, value ? [group, value] : [group], signal);
  return rows.map(row => ({ group: row[group], value: value ? row[value] : null }));
}

export function bindCitedSnapshot(citation: number, version: number, item: AssistantMessageItem, artifacts: ConversationArtifact[]) {
  const { payload } = item;
  if (item.status !== "completed" || payload.completion_disposition !== "complete"
    || payload.phase === "commentary" || payload.role !== "assistant") return null;
  const evidence = payload.evidence[citation - 1];
  const id = evidence?.artifact_id;
  const locator = evidence?.locator;
  const source = locator?.value;
  if (!evidence?.id || !/^artifact_[A-Za-z0-9_-]+$/.test(id) || locator?.kind !== "artifact"
    || !source || typeof source !== "object" || !("citation_index" in source) || source.citation_index !== citation
    || !("artifact_id" in source) || source.artifact_id !== id
    || !payload.artifact_refs.some(ref => ref.artifact_id === id)
    || payload.content.match(/\{\{cite:artifact_[A-Za-z0-9_-]+\}\}/g)?.[citation - 1] !== `{{cite:${id}}}`) return null;
  const matches = artifacts.filter(a => a.id === id);
  const a = matches[0];
  if (matches.length !== 1 || !item.session_id || !item.run_id
    || a.session_id !== item.session_id || a.run_id !== item.run_id) return null;
  return bindArtifactSnapshot(a, version);
}
