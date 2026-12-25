import { invokeBoundDlcOperation } from "../dlc/extensionHost";
import { selectActiveConversationId, useWorkspaceStore } from "../../stores/workspaceStore";
import { listProjectResources } from "../resources/projectResourceRepository";
import type { DataSpec, Values } from "./template";

type Binding = { project_id: string; binding_generation: string };
type Chunk = { path: string; content: string; sha256: string; offset: number; next_offset: number; content_truncated: boolean };

async function workspace(session: string | undefined, projectId: string, signal: AbortSignal, generation?: string) {
  function check() {
    signal.throwIfAborted();
    const state = useWorkspaceStore.getState();
    if (projectId !== state.activeProjectId || (!session && !generation)
      || (session && selectActiveConversationId(state) !== session)) throw Error();
  }
  check();
  const { binding } = await invokeBoundDlcOperation<{ binding?: Binding }>(
    "dbfox.workspace", "binding.get", {}, { projectId, signal });
  check();
  if (!binding?.binding_generation || binding.project_id !== projectId) throw Error();
  if (generation && binding.binding_generation !== generation) throw Error();
  const invoke = async <T>(operation: "files.page" | "files.read" | "files.write", input: object) => {
    check();
    const output = await invokeBoundDlcOperation<T>("dbfox.workspace", operation,
      { ...input, binding_generation: binding.binding_generation }, { projectId, signal });
    check();
    return output;
  };
  return Object.assign(invoke, { generation: binding.binding_generation });
}

export async function saveDocument(session: string | undefined, projectId: string, content: string, app: boolean, signal: AbortSignal, generation?: string) {
  const invoke = await workspace(session, projectId, signal, generation);
  const path = "view-" + crypto.randomUUID().slice(0, 8) + (app ? ".html" : ".md");
  const result = await invoke<{ created: boolean; path: string }>("files.write", { path, content });
  if (!result.created || result.path !== path) throw Error();
  return path;
}

// A bounded calculation output, not a general file API. The UI can only read
// projected columns after a click on a host-owned button naming the exact path.
export async function readWorkspaceRows(session: string | undefined, projectId: string, path: string, fields: string[],
  signal: AbortSignal, generation?: string) {
  const invoke = await workspace(session, projectId, signal, generation);
  let sha = "", offset = 0;
  const chunks: string[] = [];
  for (;;) {
    const part = await invoke<Chunk>("files.read", { path, offset });
    if (part.path !== path || part.offset !== offset || !part.sha256 || (sha && sha !== part.sha256)) throw Error();
    sha = part.sha256;
    chunks.push(part.content);
    if (!part.content_truncated) break;
    if (!Number.isSafeInteger(part.next_offset) || part.next_offset <= offset) throw Error();
    offset = part.next_offset;
  }
  const data: unknown = JSON.parse(chunks.join("").replace(/^\uFEFF/, ""));
  if (!Array.isArray(data)) throw Error();
  const rows: Values[] = data.map((record: unknown) => {
    if (!record || typeof record !== "object" || Array.isArray(record)) throw Error();
    return Object.fromEntries(fields.map(field => {
      if (!Object.hasOwn(record, field)) throw Error();
      const cell: unknown = (record as Record<string, unknown>)[field];
      if (cell === null || typeof cell === "string" || typeof cell === "boolean" ||
        (typeof cell === "number" && Number.isFinite(cell) && (!Number.isInteger(cell) || Number.isSafeInteger(cell)))) {
        return [field, cell] as const;
      }
      throw Error();
    }));
  });
  return { rows, sha, generation: invoke.generation };
}

export async function readColumnarPage(session: string | undefined, project: string, input: object,
  signal: AbortSignal, generation?: string) {
  const invoke = await workspace(session, project, signal, generation);
  const page = await invoke<{ rows: Values[]; total: number; version: string }>("files.page", input);
  return { ...page, generation: invoke.generation };
}

export type QueryGrant = { version: string | number; approval?: string };
type Answer = { rows: Values[] | null; fingerprint: string; version: string; observed_at?: string; review_sql?: string };

// Only the host owns the definition, version and approval. The iframe can
// change previously declared scalar values, never the SQL or database.
export async function queryApplication(projectId: string, session: string | undefined, spec: DataSpec,
  parameters: Values, grant: QueryGrant | undefined, signal: AbortSignal) {
  function check() {
    signal.throwIfAborted();
    const current = useWorkspaceStore.getState();
    if (current.activeProjectId !== projectId || (session && selectActiveConversationId(current) !== session)) throw Error();
  }
  check();
  if (!spec.query || !spec.fields) throw Error();
  const database = spec.query.database;
  const version = grant?.version ?? (await listProjectResources(projectId))
    .find(d => d.kind === "dbfox.data.database" && d.id === database)?.version;
  check();
  if (version === undefined) throw Error();
  const result = await invokeBoundDlcOperation<Answer>("dbfox.data", "query.application", {
    database_id: database, resource_version: version, sql: spec.query.sql,
    parameters, fields: spec.fields, approval: grant?.approval,
  }, {projectId, signal});
  check();
  if (result.version !== String(version) || !result.fingerprint) throw Error();
  return { ...result, resourceVersion: version };
}
