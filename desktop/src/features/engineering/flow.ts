import { z } from "zod";
import { invokeBoundDlcOperation } from "../dlc/extensionHost";

export const kinds = {
  source: "数据库",
  dataset: "数据集",
  sql: "SQL",
  profile: "关联探查",
  check: "质量检查",
  python: "Python",
};
export const idPattern = /^[a-z][a-z0-9_]{0,31}$/;
const identifier = z.string().regex(idPattern);
export const parameters = z.record(z.string(), z.union([z.string(), z.number(), z.boolean(), z.null()]));
export const definition = z
  .strictObject({
    flow: z.string().regex(/^[a-zA-Z0-9_-]{1,64}$/),
    version: z.literal(1),
    params: parameters,
    nodes: z.array(
      z.strictObject({
        id: identifier,
        kind: z.enum(["source", "dataset", "sql", "profile", "check", "python"]),
        inputs: z.array(identifier).max(4),
        code: z.string().max(8192).default(""),
        database_id: z.string().default(""),
        resource_version: z.string().default(""),
        keys: z
          .array(z.tuple([z.string(), z.string()]))
          .max(8)
          .default([]),
        grain: z.string().max(512).default(""),
        x: z.number(),
        y: z.number(),
      }),
    ),
  })
  .refine((f) => new Set(f.nodes.map((n) => n.id)).size === f.nodes.length);
export type Flow = z.infer<typeof definition>;
export type Step = Flow["nodes"][number];
export type Ref = { database_id: string; resource_version: string };
export type Source = Ref & { name: string; dialect?: string; row_count?: number; columns?: { name: string; type: string }[] };
type Measure = {
  fields: string[];
  basis: string[];
  distinct: number;
  missing: number;
  duplicate_rows: number;
  quartiles?: string[];
};
export type Result = {
  grain_checks?: Measure[];
  id: string;
  inputs: string[];
  status: "success" | "failed" | "waiting" | "blocked" | "cached" | "review";
  output?: Ref;
  rows?: number;
  ms: number;
  error?: string;
  warnings: string[];
  grouping?: string[];
  time_grain?: string[];
  query_result?: string;
  artifact?: string;
};
export type Report = {
  id: string;
  flow: string;
  actor: "user" | "pi";
  running?: string;
  file_sha?: string;
  cancelled?: boolean;
  started: string;
  target?: string;
  planned: number;
  comparison?: {
    base_run: string;
    changed_nodes: string[];
    previous_errors: Record<string, string>;
    unchanged_checks_now_empty: string[];
  } | null;
  revision: string;
  results: Result[];
};
export function comparisonNotes(report: Report): string[] {
  const comparison = report.comparison;
  if (!comparison) return [];
  const notes: string[] = [];
  const changed = new Set(comparison.changed_nodes);
  if (changed.size) notes.push("配置或参数有变动的节点 · " + [...changed].join("、"));
  for (const [id, error] of Object.entries(comparison.previous_errors)) {
    const result = report.results.find((node) => node.id === id);
    const previous = error === "FLOW_VIOLATIONS" ? "曾发现违规行" : "此前异常 " + error;
    let outcome = result ? "本次" + labels[result.status] : "本次未执行";
    if (comparison.unchanged_checks_now_empty.includes(id)) {
      outcome = "原检查本次返回零行，请确认数据覆盖范围";
    } else if (error === "FLOW_VIOLATIONS" && result?.status === "success" && changed.has(id)) {
      outcome = "本次定义或参数已变，原检查仍待复核";
    }
    notes.push(id + " · " + previous + "，" + outcome);
  }
  return notes;
}

export type Sample = { matched: number; stats?: Measure; columns: [string, string][]; rows: (string | null)[][]; total: number };
export const labels = {
  review: "待核对",
  success: "完成",
  cached: "已复用",
  failed: "异常",
  waiting: "待回导",
  blocked: "上游未通过",
};
export const errors: Record<string, string> = {
  FLOW_DUCKDB_SCOPE: "当前表达式超出受管 DuckDB 的支持范围。可改用源端 SQL 或本机 Python。",
  FLOW_CAST_REQUIRED: "导出前请将 HUGEINT、INTERVAL 或带时区的时间转换为明确的兼容类型。",
  FLOW_PYTHON_ERROR: "Python 运行失败。",
  FLOW_ENVIRONMENT: "未安装开放计算环境。",
  FLOW_REVIEW_REQUIRED: "需要确认后才能执行本地程序。",
  FLOW_CANCELLED: "本次执行已取消。",
  FLOW_WINDOW: "窗口检查未发现异常，仍需确认总体范围。",
  FLOW_UPSTREAM: "先检查上游异常或待回导的结果。",
  FLOW_VIOLATIONS: "查询返回了违反规则的记录，查看结果定位差异。",
  FLOW_KEYS_REQUIRED: "按顺序选择两个输入，再选择对应的关联列。",
  FLOW_MISSING_PARAMETER: "请在参数页定义 SQL 引用的变量。",
  COMPUTE_SQL_REJECTED: "只读校验未通过。请明确列名，检查语法、字段和数据权限。",
  FLOW_INPUT_COUNT: "请连接输入节点。",
  COMPUTE_UNUSED_INPUT: "SQL 需要引用全部已连接的输入。",
  COMPUTE_INPUT_UNAVAILABLE: "输入版本或授权已变化，请重新选择。",
  FLOW_PYTHON_CHANGED: "输入或代码已变化，请重新导出并回导。",
  PYTHON_EXCHANGE: "导出输入包，在外部运行经过审核的程序，再导入结果。",
  FLOW_CHECK_SCHEMA_AND_CODE: "核对输入字段、键的类型、数据范围和程序语法。",
};
export function blank(): Flow {
  return { version: 1, flow: "flow_" + crypto.randomUUID().slice(0, 8), params: {}, nodes: [] };
}
export function dataApi(projectId: string, sessionId?: string) {
  return <T>(op: string, body: object, signal?: AbortSignal) =>
    invokeBoundDlcOperation<T>("dbfox.data", op, body, {
      projectId,
      sessionId: op.startsWith("catalog.") ? undefined : sessionId,
      signal,
    });
}
export type Api = ReturnType<typeof dataApi>;
export function filesApi(projectId: string, generation: string) {
  return <T>(op: string, body: object, signal?: AbortSignal) =>
    invokeBoundDlcOperation<T>(
      "dbfox.workspace",
      "files." + op,
      { ...body, binding_generation: generation },
      { projectId, signal },
    );
}
type Chunk = { content: string; sha256: string; content_truncated: boolean; next_offset: number };
export async function readFlow(files: ReturnType<typeof filesApi>, path: string) {
  let offset = 0,
    sha = "",
    content = "";
  for (;;) {
    const part = await files<Chunk>("read", { path, offset });
    if (sha && part.sha256 !== sha) throw Error("读取期间文件发生变化，请重新打开。");
    sha = part.sha256;
    content += part.content;
    if (!part.content_truncated) break;
    if (part.next_offset <= offset) throw Error("无法继续读取文件。");
    offset = part.next_offset;
  }
  const parsed = definition.safeParse(JSON.parse(content.replace(/^\uFEFF/, "")));
  if (!parsed.success || parsed.data.flow + ".flow.json" !== path)
    throw Error("流程结构或文件名不匹配。请核对版本、节点 ID 和 flow 字段。");
  return { model: parsed.data, sha };
}
export function layout(nodes: Step[]) {
  const levels = new Map<string, number>(),
    counts = new Map<number, number>();
  for (let i = 0; i < nodes.length; i++) {
    for (const node of nodes) {
      if (!levels.has(node.id) && node.inputs.every((k) => levels.has(k))) {
        levels.set(node.id, Math.max(0, ...node.inputs.map((k) => levels.get(k)! + 1)));
      }
    }
  }
  return nodes.map((n) => {
    const level = levels.get(n.id) ?? 0,
      row = counts.get(level) ?? 0;
    counts.set(level, row + 1);
    return { ...n, x: level * 238, y: row * 118 };
  });
}
