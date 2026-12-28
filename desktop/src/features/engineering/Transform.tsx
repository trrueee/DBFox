import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import type { Api, Ref, Source, Step } from "./flow";
import { identifier as q } from "./rules";

type Field = { name: string; type: string };
type Schema = { columns: Field[] };
const filters = ["=", "<>", ">", ">=", "<", "<=", "IS NULL", "IS NOT NULL"];
const casts = ["VARCHAR", "BIGINT", "DOUBLE", "DECIMAL(18,2)", "DATE", "TIMESTAMP", "BOOLEAN"];
const aggregates = ["SUM", "AVG", "MIN", "MAX", "COUNT"];
const literal = (value: string) => "'" + value.replaceAll("'", "''") + "'";

function Recipe({ node, fields, change }: { node: Step; fields: Field[]; change: (sql: string) => void }) {
  const quality = node.kind === "check";
  const [op, setOp] = useState(quality ? "缺失值" : "筛选");
  const [field, setField] = useState(fields[0].name);
  const [selected, setSelected] = useState<string[]>([]);
  const [filter, setFilter] = useState("=");
  const [value, setValue] = useState("");
  const [cast, setCast] = useState(casts[0]);
  const [fn, setFn] = useState(aggregates[0]);
  const [parameter, setParameter] = useState(false);
  const group = selected.map(q).join(", ");
  const name = q(field);
  const cols = fields.map((c) => q(c.name)).join(", ");
  const from = "\nFROM " + q(node.inputs[0]);
  const condition = filter.startsWith("IS ") ? filter : filter + " " + (parameter ? "$" + value : literal(value));
  const replace = (expr: string) =>
    fields.map((c) => (c.name === field ? expr + " AS " + name : q(c.name))).join(", ");
  const templates: Record<string, string> = {
    筛选: cols + from + "\nWHERE " + name + " " + condition,
    清理空白: replace("NULLIF(TRIM(CAST(" + name + " AS VARCHAR)), '')") + from,
    类型转换: replace("CAST(" + name + " AS " + cast + ")") + from,
    去重: "DISTINCT " + (group || cols) + from,
    选列: group + from,
    聚合:
      (group ? group + ", " : "") +
      fn +
      "(" +
      name +
      ") AS " +
      q(fn.toLowerCase() + "_" + field) +
      from +
      (group ? "\nGROUP BY " + group : ""),
    缺失值: cols + from + "\nWHERE " + name + " IS NULL OR TRIM(CAST(" + name + " AS VARCHAR)) = ''",
    重复键: cols + from + "\nQUALIFY COUNT(*) OVER (PARTITION BY " + group + ") > 1",
    非法数字:
      cols +
      from +
      "\nWHERE " +
      name +
      " IS NOT NULL AND REGEXP_EXTRACT(TRIM(CAST(" +
      name +
      " AS VARCHAR)), '^[+-]?[0-9]+([.][0-9]+)?$') = ''",
  };
  const multi = ["选列", "聚合", "去重", "重复键"].includes(op);
  const invalid =
    (["选列", "重复键"].includes(op) && !group) ||
    (op === "筛选" && parameter && !filter.startsWith("IS ") && !/^[a-zA-Z_][a-zA-Z0-9_]*$/.test(value));
  const options = (items: string[]) => items.map((i) => <option key={i}>{i}</option>);
  return (
    <details className="prep-recipe">
      <summary>{quality ? "生成异常明细查询" : "按字段配置转换"} · 可继续编辑 SQL</summary>
      <div className="prep-row">
        <select aria-label="处理方式" value={op} onChange={(e) => setOp(e.target.value)}>
          {options(
            quality
              ? ["缺失值", "重复键", "非法数字", "筛选"]
              : ["筛选", "选列", "清理空白", "类型转换", "去重", "聚合"],
          )}
        </select>
        {op === "聚合" && (
          <select aria-label="汇总方式" value={fn} onChange={(e) => setFn(e.target.value)}>
            {options(aggregates)}
          </select>
        )}
        {(!multi || op === "聚合") && (
          <select aria-label="处理字段" value={field} onChange={(e) => setField(e.target.value)}>
            {fields.map((c) => (
              <option key={c.name} value={c.name}>
                {c.name} · {c.type}
              </option>
            ))}
          </select>
        )}
        {op === "筛选" && (
          <>
            <select aria-label="比较方式" value={filter} onChange={(e) => setFilter(e.target.value)}>
              {options(filters)}
            </select>
            {!filter.startsWith("IS ") && (
              <>
                <input
                  aria-label="比较值"
                  value={value}
                  placeholder={parameter ? "参数名" : "比较值"}
                  onChange={(e) => setValue(e.target.value)}
                />
                <label>
                  <input type="checkbox" checked={parameter} onChange={(e) => setParameter(e.target.checked)} />
                  引用参数
                </label>
              </>
            )}
          </>
        )}
        {op === "类型转换" && (
          <select aria-label="目标类型" value={cast} onChange={(e) => setCast(e.target.value)}>
            {options(casts)}
          </select>
        )}
      </div>
      {multi && (
        <div className="prep-row">
          <small>
            {op === "聚合"
              ? "按以下字段分组，留空汇总整表"
              : op === "去重"
                ? "仅输出所选字段的唯一组合，留空整行去重"
                : op === "选列"
                  ? "按点击顺序输出"
                  : "按以下字段检查重复，返回所有重复明细"}
          </small>
          {fields.map((c) => (
            <button
              key={c.name}
              aria-pressed={selected.includes(c.name)}
              onClick={() =>
                setSelected(
                  selected.includes(c.name) ? selected.filter((s) => s !== c.name) : [...selected, c.name],
                )
              }
            >
              {c.name}
            </button>
          ))}
        </div>
      )}
      <button disabled={invalid} onClick={() => change("SELECT " + templates[op])}>
        生成并替换 SQL
      </button>
    </details>
  );
}

export function Inputs({
  api,
  node,
  refs,
  sources,
  change,
}: {
  api: Api;
  node: Step;
  refs: (Ref | undefined)[];
  sources: Step[];
  change: (code: string) => void;
}) {
  const schemas = useQuery({
    queryKey: ["prep-inputs", refs],
    enabled: !!refs.length && refs.every(Boolean),
    retry: false,
    queryFn: ({ signal }) => Promise.all(refs.map((ref) => api<Schema>("datasets.describe", ref!, signal))),
  });
  if (!schemas.data)
    return (
      <small>{schemas.isError ? "输入版本不可用，请重新运行上游。" : "运行上游后可浏览字段并配置转换。"}</small>
    );
  const fields = schemas.data[0]?.columns;
  return (
    <>
      {schemas.data.map(({ columns }, i) => (
        <details key={node.inputs[i]}>
          <summary>
            {node.inputs[i]} · {columns.length} 列 ·{" "}
            {sources.find((n) => n.id === node.inputs[i])?.grain || "粒度待确认"}
          </summary>
          <div className="prep-row">
            {columns.map((c) => (
              <code key={c.name}>
                {c.name} · {c.type}
              </code>
            ))}
          </div>
        </details>
      ))}
      {fields?.length > 0 && refs.length === 1 && (node.kind === "sql" || node.kind === "check") && (
        <Recipe key={JSON.stringify(fields)} node={node} fields={fields} change={change} />
      )}
      {node.kind === "sql" && refs.length === 2 && (
        <small>可在「关联探查」中配置复合键，实测放大风险并生成关联 SQL。</small>
      )}
    </>
  );
}

export function DatasetColumns({ api, node }: { api: Api; node: Step }) {
  const ref = { database_id: node.database_id, resource_version: node.resource_version };
  const data = useQuery({
    queryKey: ["prep-dataset", ref],
    enabled: !!ref.database_id,
    retry: false,
    queryFn: ({ signal }) =>
      api<Source & { input_versions: { alias: string; resource: { id: string } }[]; python_execution?: string }>(
        "datasets.describe",
        ref,
        signal,
      ),
  });
  const d = data.data;
  return d ? (
    <details open>
      <summary>
        {d.name} · {d.row_count} 行 · {d.columns?.length} 列
      </summary>
      <small>
        {d.python_execution === "local_python" ? "本机 Python" : d.python_execution ? "外部回导，执行未验证" : ""}{" "}
        {d.input_versions.map((i) => i.alias + " · " + i.resource.id.slice(-8)).join(" / ")}
      </small>
      <div className="prep-row">
        {d.columns?.map((c) => (
          <code key={c.name}>
            {c.name} · {c.type}
          </code>
        ))}
      </div>
    </details>
  ) : null;
}
