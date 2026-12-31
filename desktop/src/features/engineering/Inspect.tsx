import { ResultChart } from "./ResultChart";
import { joinQuery, keyExceptions } from "./rules";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { type Api, type Step, type Ref, type Sample, type Result, errors, labels } from "./flow";

const evidence: Record<string, string> = {
  group_by: "本节点分组列", previous_group: "所选历史运行的分组列 · 仅供对照",
  physical: "目录主键", confirmed: "人工确认", observation: "历史观察", hypothesis: "业务假设",
};
type Detail = {
  resource_version: string;
  table: { schema_name: string; table_name: string };
  columns: { column_name: string; data_type: string; column_comment?: string }[];
  memory: { kind: string; premise_changed?: boolean; grain_keys?: string[]; unit?: string; time_basis?: string; grain?: string; topic: string; statement: string; applies_to: string; basis: string }[];
};
export function Catalog({ api, node, change, dialect }: { dialect?: string; api: Api; node: Step; change: (code: string) => void }) {
  const mark = dialect === "mysql" ? "`" : '"';
  const quote = (s: string) => mark + s.replaceAll(mark, mark + mark) + mark;
  const [filter, setFilter] = useState("");
  const [table, setTable] = useState("");
  const database_id = node.database_id;
  const tables = useQuery({
    queryKey: ["prep-catalog", database_id, node.resource_version, filter],
    retry: false,
    queryFn: ({ signal }) =>
      api<{ tables: { qualified_name: string }[]; has_more: boolean }>(
        "catalog.tables",
        { database_id, name_filter: filter.trim() || undefined },
        signal,
      ),
  });
  const detail = useQuery({
    queryKey: ["prep-detail", database_id, node.resource_version, table],
    enabled: !!table,
    retry: false,
    queryFn: ({ signal }) => api<Detail>("catalog.table", { database_id, table }, signal),
  });
  const d = detail.data;
  return (
    <div>
      <div className="prep-row">
        <input
          aria-label="按表名查找"
          placeholder="查找表"
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
        />
        <select aria-label="查看表结构" value={table} onChange={(e) => setTable(e.target.value)}>
          <option value="">表结构与业务含义</option>
          {tables.data?.tables.map((t) => (
            <option key={t.qualified_name}>{t.qualified_name}</option>
          ))}
        </select>
      </div>
      {tables.data?.has_more && <small>仅列出前 20 张表，可输入名称筛选。</small>}
      {(tables.isError || detail.isError || tables.data?.tables.length === 0) && (
        <small>未找到表，请在数据库工作台刷新目录或更改搜索词。</small>
      )}
      {d && d.resource_version === node.resource_version && (
        <details open>
          <summary>
            {table} · {d.columns.length} 列
          </summary>
          {d.memory.map((m, i) => (
            <p key={i}>
              {m.premise_changed && <strong>依据已变更或到期，结论待复核 · </strong>}
              {evidence[m.kind] ?? "待核实"} · {m.topic} · {m.statement}（{m.applies_to}）
              <small>{[m.grain, m.grain_keys?.join(" + "), m.unit, m.time_basis].filter(Boolean).join(" · ")}</small>
              <small>依据 · {m.basis}</small>
            </p>
          ))}
          <div className="prep-row">
            {d.columns.map((c) => (
              <code key={c.column_name}>
                {c.column_name} {c.data_type} {c.column_comment}
              </code>
            ))}
          </div>
          <button
            type="button"
            onClick={() =>
              change(
                "SELECT " +
                  d.columns.map((c) => quote(c.column_name)).join(", ") +
                  "\nFROM " +
                  quote(d.table.schema_name) +
                  "." +
                  quote(d.table.table_name),
              )
            }
          >
            用表字段替换查询
          </button>
        </details>
      )}
    </div>
  );
}

type Columns = { columns: { name: string; type: string }[] };
export function Keys({
  api,
  node,
  parents,
  sources,
  change,
  check,
  join,
}: {
  join: (sql: string) => void;
  check: (sql: string) => void;
  sources: Step[];
  api: Api;
  node: Step;
  parents: (Ref | undefined)[];
  change: (keys: Step["keys"]) => void;
}) {
  const [cardinality, setCardinality] = useState<"one" | "many">("many");
  const [amount, setAmount] = useState<[string, string]>(["", ""]);
  type Candidate = { basis: string; columns: Step["keys"]; differences: string[]; ambiguous: boolean };
  const links = useQuery({
    queryKey: ["prep-links", sources.map((s) => [s.database_id, s.resource_version, s.code])],
    enabled: sources.length === 2 && sources.every((s) => s.kind === "source" && !!s.database_id && !!s.code),
    retry: false,
    queryFn: ({ signal }) => api<{ candidates: Candidate[] }>("flows.links", { sources }, signal),
  });
  const cols = useQuery({
    queryKey: ["prep-keys", parents],
    enabled: parents.length === 2 && parents.every(Boolean),
    retry: false,
    queryFn: ({ signal }) => Promise.all(parents.map((p) => api<Columns>("datasets.describe", p!, signal))),
  });
  const [a, b] = cols.data ?? [];
  const pairs =
    a?.columns.flatMap((l) =>
      b.columns
        .filter((r) => r.type === l.type && r.name.toLowerCase() === l.name.toLowerCase())
        .map((r) => [l.name, r.name] as [string, string]),
    ) ?? [];
  return (
    <>
      <p>核对两侧的粒度、缺失、重复和关联放大。复合键按行配对，类型必须一致。</p>
      {!a && <small>连接两个来源并运行上游后，可从实际字段中选择。</small>}
      {links.data?.candidates.map((c, i) => (
        <div key={i}>
          <button onClick={() => change(c.columns)}>
            {c.basis === "reviewed_key_roles" ? "已确认的键角色" : "目录推断"} ·{" "}
            {c.columns.map((p) => p.join(" ↔ ")).join("，")}
          </button>
          <small>
            {c.ambiguous ? "存在歧义，" : ""}需实测覆盖率。
            {c.differences.length ? "核对差异 · " + c.differences.join("、") : ""}
          </small>
        </div>
      ))}
      {!links.data?.candidates.length && pairs.length > 0 && (
        <div className="prep-row">
          <small>同名同类型的字段，仅作匹配线索。逐项确认业务含义后加入关联键。</small>
          {pairs.map((pair) => (
            <button
              key={pair[0]}
              disabled={node.keys.length >= 8 || node.keys.some(([l, r]) => l === pair[0] || r === pair[1])}
              onClick={() => change([...node.keys, pair])}
            >
              ＋ {pair[0]}
            </button>
          ))}
        </div>
      )}
      {node.keys.map((pair, i) => (
        <div className="prep-row" key={i}>
          {pair.map((field, j) => (
            <label key={j}>
              {node.inputs[j] ?? "待连接"}
              <input
                list={"fields" + j}
                value={field}
                onChange={(e) => {
                  const keys = structuredClone(node.keys);
                  keys[i][j] = e.target.value;
                  change(keys);
                }}
              />
            </label>
          ))}
          <button onClick={() => change(node.keys.filter((_, k) => k !== i))}>移除</button>
        </div>
      ))}
      {cols.data?.map((d, j) => (
        <datalist key={j} id={"fields" + j}>
          {d.columns.map((c) => (
            <option key={c.name} value={c.name}>
              {c.type}
            </option>
          ))}
        </datalist>
      ))}
      <button disabled={node.keys.length >= 8} onClick={() => change([...node.keys, ["", ""]])}>
        ＋ 关联列
      </button>
      {a && b && node.keys.length > 0 && (
        <>
          <div className="prep-row">
            {(["LEFT", "INNER", "FULL OUTER"] as const).map((how, i) => (
              <button
                key={how}
                disabled={node.keys.some(
                  ([l, r]) => !a.columns.some((c) => c.name === l) || !b.columns.some((c) => c.name === r),
                )}
                onClick={() => join(joinQuery(node, a.columns, b.columns, how))}
              >
                生成{["左", "内", "全外"][i]}关联
              </button>
            ))}
            <small>保留两侧所有列，同名右列加 right_ 前缀。关联前请检查放大和未匹配风险。</small>
          </div>
          <details>
            <summary>按键生成对账检查</summary>
            <p>分别汇总两侧，列出空键、缺失和超出预期的重复。可选同单位的精确金额列，检查空值和总额差异。</p>
            <div className="prep-row">
              <select
                aria-label="期望基数"
                value={cardinality}
                onChange={(e) => setCardinality(e.target.value as "one" | "many")}
              >
                <option value="many">左一对右多</option>
                <option value="one">一对一</option>
              </select>
              {[a, b].map((d, j) => (
                <label key={j}>
                  {node.inputs[j]}
                  <select
                    value={amount[j]}
                    onChange={(e) => {
                      const pair: [string, string] = [...amount];
                      pair[j] = e.target.value;
                      setAmount(pair);
                    }}
                  >
                    <option value="">不比较金额</option>
                    {d.columns
                      .filter((c) => /^(U?(TINY|SMALL|BIG|HUGE)?INT(EGER)?$|DECIMAL\()/.test(c.type))
                      .map((c) => (
                        <option key={c.name}>{c.name}</option>
                      ))}
                  </select>
                </label>
              ))}
              <button
                disabled={
                  !!amount[0] !== !!amount[1] ||
                  new Set(node.keys.map((pair) => pair[0])).size !== node.keys.length ||
                  new Set(node.keys.map((pair) => pair[1])).size !== node.keys.length ||
                  node.keys.some(([l, r]) => l === amount[0] || r === amount[1]) ||
                  node.keys.some(([l, r]) => {
                    const type = a.columns.find((c) => c.name === l)?.type;
                    return !type || type !== b.columns.find((c) => c.name === r)?.type;
                  })
                }
                onClick={() => check(keyExceptions(node, cardinality, amount[0] ? amount : undefined))}
              >
                生成可编辑的异常查询
              </button>
            </div>
          </details>
        </>
      )}
    </>
  );
}

export function Output({ api, result, profile }: { api: Api; result: Result; profile: boolean }) {
  const [offset, setOffset] = useState(0);
  const [fields, setFields] = useState<string[]>([]);
  const [subset, setSubset] = useState("all");
  const [sort, setSort] = useState<{sort_by: string; descending: boolean}>();
  function rank(name: string) {
    setOffset(0);
    setSort(sort?.sort_by !== name ? { sort_by: name, descending: true }
      : sort.descending ? { sort_by: name, descending: false } : undefined);
  }
  function inspect(keys: string[], mode = "all") {
    setFields(keys);
    setSubset(mode);
    setOffset(0);
  }
  const { data, isError, isFetching } = useQuery({
    queryKey: ["prep-preview", result.output, offset, fields, subset, sort],
    enabled: !!result.output,
    gcTime: 0,
    retry: false,
    queryFn: ({ signal }) => api<Sample>("flows.preview", { ...result.output, offset, fields, subset, ...sort }, signal),
  });
  const metrics =
    data && profile ? Object.fromEntries(data.columns.map(([key], i) => [key, data.rows[0]?.[i]])) : null;
  return (
    <>
      <div className="prep-row">
        <strong>
          {result.id} · {labels[result.status]}
        </strong>
        {result.ms} ms
        {result.error && <span role="alert">{errors[result.error] ?? result.error}</span>}
      </div>
      {result.inputs.length > 0 && (
        <small>
          输入 · {result.inputs.join("、")} → {result.id}
        </small>
      )}
      {result.grain_checks?.map((m) => (
        <div className="prep-row" key={m.fields.join("/")}>
          <small>{m.basis.map((k) => evidence[k] ?? k.replace("input/", "上游键 · ")).join(" / ")} · 当前快照实测</small>
          <button onClick={() => inspect(m.fields, m.missing ? "missing" : m.duplicate_rows ? "duplicate" : "all")}>
            {m.fields.join(" + ")} · 空键 {m.missing} 行 · 重复组内 {m.duplicate_rows} 行
          </button>
        </div>
      ))}
      {!!result.grouping?.length && (
        <div className="prep-row">
          <small>本节点与上游 SQL 的明确分组列 · 仅作粒度线索，需核对实际统计对象</small>
          {result.grouping.map((group) => (
            <code key={group}>{group}</code>
          ))}
        </div>
      )}
      {!!result.time_grain?.length && (
        <div className="prep-row">
          <small>本节点与上游的时间转换 · 同一时间段内的先后顺序需查看原始时间</small>
          {result.time_grain.map((item) => <code key={item}>{item}</code>)}
        </div>
      )}
      {result.warnings.length > 0 && (
        <details open={!!result.error}>
          <summary>运行提示 · {result.warnings.length}</summary>
          {result.warnings.map((w, i) => (
            <p key={i}>{w}</p>
          ))}
        </details>
      )}
      {isError && <p role="alert">无法读取结果，请检查数据权限与字段。
        {sort && <button onClick={() => setSort(undefined)}>清除排序</button>}
        {!!fields.length && <button onClick={() => inspect([])}>返回全部行</button>}
      </p>}
      {isFetching && <p>正在核对快照…</p>}
      {metrics && (
        <p>
          当前输入实测 · 内连接 {metrics.inner_rows} 行 · 多对多键 {metrics.many_to_many_keys} 个<br />
          左侧 {metrics.left_rows} 行，未匹配 {metrics.left_unmatched_rows}，被放大 {metrics.left_amplified_rows}。
          右侧 {metrics.right_rows} 行，未匹配 {metrics.right_unmatched_rows}，被放大 {metrics.right_amplified_rows}
          。
        </p>
      )}
      {data && (
        <>
          <div className="prep-row">
            <span>
              计算结果 {data.total.toLocaleString()} 行 · {data.columns.length} 列 · 本页预览 {data.rows.length} 行
            </span>
            {data.matched > 25 && (
              <>
                <button disabled={!offset} onClick={() => setOffset(offset - 25)}>
                  上一页
                </button>
                {offset + 1}–{offset + data.rows.length}
                <button disabled={offset + 25 >= data.matched} onClick={() => setOffset(offset + 25)}>
                  下一页
                </button>
              </>
            )}
            <small>单元格最多显示 256 字符</small>
            {sort && <button onClick={() => { setSort(undefined); setOffset(0); }}>
              {sort.sort_by} · {sort.descending ? "降序" : "升序"} · 清除排序
            </button>}
          </div>
          <div className="prep-row prep-quality">
            <select aria-label="选择核查字段" value="" disabled={fields.length >= 8}
              onChange={(e) => inspect([...fields, e.target.value])}>
              <option value="" disabled>{fields.length ? "添加组合键列" : "核查字段或组合键…"}</option>
              {data.columns.filter(([k]) => !fields.includes(k)).map(([k]) => <option key={k}>{k}</option>)}
            </select>
            {fields.map((k) => (
              <button key={k} aria-label={"移除 " + k} onClick={() => inspect(fields.filter((x) => x !== k))}>{k} ×</button>
            ))}
            {data.stats && <>
              <small>非空唯一组合 {data.stats.distinct.toLocaleString()}</small>
              {data.stats.duplicate_rows > 0 && (
                <small title="按非空键每组保留一行时，行数减少的数量">
                  每组保留一行将减少 {(data.total - data.stats.missing - data.stats.distinct).toLocaleString()} 行
                </small>
              )}
              <button aria-pressed={subset === "all"} onClick={() => inspect(fields)}>全部</button>
              <button aria-pressed={subset === "missing"} onClick={() => inspect(fields, "missing")}>
                含空值 {data.stats.missing}
              </button>
              <button aria-pressed={subset === "duplicate"} onClick={() => inspect(fields, "duplicate")}>
                重复组内 {data.stats.duplicate_rows}
              </button>
              {data.stats.quartiles && <small>非空分布 · 最小 / P25 / 中位 / P75 / 最大
                <code>{data.stats.quartiles.join("  /  ")}</code></small>}
            </>}
          </div>
          {subset === "all" && <ResultChart data={data} />}
          <div className="prep-grid">
            <table>
              <thead>
                <tr>
                  {data.columns.map(([name, type]) => (
                    <th key={name} scope="col" aria-sort={sort?.sort_by === name
                      ? (sort.descending ? "descending" : "ascending") : undefined}>
                      <button onClick={() => rank(name)} title="按全部匹配行排序，空值置后">
                        {name} <span aria-hidden="true">{sort?.sort_by === name ? (sort.descending ? "↓" : "↑") : "↕"}</span>
                      </button>
                      <small>{type}</small>
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {data.rows.map((row, i) => (
                  <tr key={i}>
                    {row.map((v, j) => (
                      <td key={j}>{v ?? <em>NULL</em>}</td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <small>
            {result.output?.database_id} · {result.artifact}
          </small>
        </>
      )}
    </>
  );
}
