import { useState } from "react";
import { Chart } from "../generatedUi/Chart";
import type { Sample } from "./flow";

// Render the same rows as the table. A page cut from a larger result is never
// silently plotted as a complete time series or distribution.
export function ResultChart({ data }: { data: Sample }) {
  const [axis, setAxis] = useState(0);
  const [value, setValue] = useState(-1);
  const [low, setLow] = useState(-1);
  const [high, setHigh] = useState(-1);
  const [unit, setUnit] = useState("");
  const [mark, setMark] = useState("point");
  const { rows, columns } = data;
  if (rows.length < 2 || rows.length !== data.total) return null;
  const choices = columns.map(([name, type], i) => ({
    i, name, numeric: /^(U?(TINY|SMALL|BIG|HUGE)?INT(EGER)?|DOUBLE|FLOAT|DECIMAL)/.test(type),
  }));
  if (!choices.some(c => c.numeric)) return null;
  const options = choices.filter(c => c.numeric && c.i !== axis && c.i !== value)
    .map(c => <option key={c.i} value={c.i}>{c.name}</option>);
  const range = low !== -1 && high !== -1;
  const incomplete = (low === -1) !== (high === -1);
  const number = (s: string | null | undefined) => s == null || !s.trim() ? NaN : Number(s);
  const series = rows.map(row => ({ x: row[axis], y: number(row[value]),
    ...(range && { lower: number(row[low]), upper: number(row[high]) }) }));
  const usable = series.every(r => r.x != null && Number.isFinite(r.y)) &&
    new Set(series.map(r => r.x)).size === series.length && (!range || low !== high);
  const title = columns[value]?.[0];
  const spec = { mark, height: 165,
    encoding: { x: { field: "x", type: "ordinal", sort: null, title: columns[axis][0] },
                y: { field: "y", type: "quantitative", title: unit || title } },
    ...(range && {interval: { lower: "lower", upper: "upper", label: columns[low][0] + " – " + columns[high][0] }}) };
  return <details className="prep-chart">
    <summary>绘制结果与区间</summary>
    <div className="prep-row">
      <label>分组<select aria-label="分组" value={axis} onChange={e => {
        setAxis(+e.target.value); setUnit(""); setValue(-1); setLow(-1); setHigh(-1);
      }}>{choices.map(c => <option value={c.i} key={c.i}>{c.name}</option>)}</select></label>
      <label>数值<select aria-label="数值" value={value} onChange={e => {
        setUnit(""); setValue(+e.target.value); setLow(-1); setHigh(-1);
      }}><option value={-1}>选择指标</option>
        {choices.filter(c => c.numeric && c.i !== axis).map(c => <option value={c.i} key={c.i}>{c.name}</option>)}
      </select></label>
      <label>下界<select aria-label="下界" value={low} onChange={e => setLow(+e.target.value)}><option value={-1}>无</option>{options}</select></label>
      <label>上界<select aria-label="上界" value={high} onChange={e => setHigh(+e.target.value)}><option value={-1}>无</option>{options}</select></label>
      <select aria-label="绘制方式" value={mark} onChange={e => setMark(e.target.value)}>
        <option value="point">点图</option><option value="line">折线</option>
      </select>
      <input aria-label="指标和单位" placeholder="指标和单位" value={unit} onChange={e => setUnit(e.target.value)} />
    </div>
    {value >= 0 && (incomplete || !usable ?
      <small>请选择无空值、每组一行的结果，区间需要两个不同的边界字段。</small> :
      <Chart data={series} label={unit || title} spec={JSON.stringify(spec)} />)}
  </details>;
}
