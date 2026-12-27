import { Decimal } from "decimal.js";
import { fieldKind, filtersFor, type Aggregate, type Block, type FilterBlock, type SurfaceSpec } from "../src/surfaces/index.ts";
import type { Cell, DataPage } from "../src/types.ts";

const Exact = Decimal.clone({precision: 80});
export type Measure = Decimal | null;
export type Picks = Record<string, number[]>;

export function reduceCells(values:Cell[], op:Aggregate):Measure {
  const valid = values.filter(x => x !== null);
  if (op === "valid") return new Exact(valid.length);
  if (op === "distinct") return new Exact(new Set(valid).size);
  if (!valid.length) return null;
  const nums = valid.map(x => new Exact(String(x)));
  if (op === "min") return Exact.min(...nums);
  if (op === "max") return Exact.max(...nums);
  if (op === "median") {
    nums.sort((a,b) => a.cmp(b));
    const n = nums.length;
    return nums[Math.floor(n/2)].plus(nums[Math.floor((n-1)/2)]).div(2);
  }
  const sum = nums.reduce((a,b) => a.plus(b));
  return op === "mean" ? sum.div(nums.length) : sum;
}

export function format(value:Measure, digits?:number) {
  if (!value?.isFinite()) return "—";
  const [integer, fraction] = value.toFixed(digits ?? Math.min(6, value.decimalPlaces())).split(".");
  return integer.replace(/\B(?=(\d{3})+(?!\d))/g, ",") + (fraction ? "." + fraction : "");
}

export function compare(a:Cell,b:Cell,numeric:boolean) {
  if (a === b) return 0;
  if (a === null || b === null) return a === null ? -1 : 1;
  return numeric ? new Exact(String(a)).cmp(String(b)) : String(a).localeCompare(String(b));
}

export const indexOf = (page:DataPage, field:string) => page.columns.findIndex(c => c.name === field);

export function choices(filter:FilterBlock,page:DataPage) {
  const i = indexOf(page,filter.field);
  const unique = new Map<Cell,number>();
  page.rows.forEach((row,index) => {
    if (!unique.has(row[i]) && (filter.mode !== "range" || row[i] !== null)) unique.set(row[i],index+1);
  });
  const options = Array.from(unique);
  if (filter.mode === "range") {
    const numeric = fieldKind(page.columns[i].type) === "number";
    options.sort(([a],[b]) => compare(a,b,numeric));
  }
  return options;
}

export function evaluate(spec:SurfaceSpec,pages:DataPage[],picks:Picks,params:Record<string,number>) {
  const byId = new Map(pages.map(p => [p.id,p]));
  const filters = spec.blocks.filter(b => b.type === "filter");
  const values = new Map<string,Measure>();
  const views = new Map<string,DataPage>();
  const operand = (x:string|number) => typeof x === "number" ? new Exact(x) : values.get(x);
  function matches(page:DataPage, f:FilterBlock) {
    const from = byId.get(f.source)!;
    const input = indexOf(from, f.field);
    const output = indexOf(page, f.field);
    const selected = picks[f.id] ?? f.selected ?? [];
    const allowed = selected.map(n => from.rows[n-1][input]);
    const numeric = fieldKind(from.columns[input].type) === "number";
    if (f.mode === "range" && allowed.length) {
      const [low,high] = allowed.sort((a,b) => compare(a,b,numeric));
      return (row:Cell[]) => row[output] !== null && low !== null &&
        compare(row[output],low,numeric) >= 0 && compare(row[output],high,numeric) <= 0;
    }
    return (row:Cell[]) => !allowed.length || allowed.some(v => compare(row[output],v,numeric) === 0);
  }
  for (const b of spec.blocks) {
    if (b.type === "parameter") values.set(b.id,new Exact(params[b.id] ?? b.value));
    if (b.type === "formula") {
      const a = operand(b.left);
      const c = operand(b.right);
      values.set(b.id,!a || !c ? null : b.op === "add" ? a.plus(c) :
        b.op === "subtract" ? a.minus(c) : b.op === "multiply" ? a.mul(c) :
        c.isZero() ? null : a.div(c));
    }
    if (!("source" in b)) continue;
    const src = byId.get(b.source)!;
    if (b.type === "filter") { views.set(b.id, src); continue; }
    const tests = filtersFor(b,filters).map(f => matches(src,f));
    const rows = tests.length ? src.rows.filter(row => tests.every(test => test(row))) : src.rows;
    views.set(b.id,{...src,rows,total:rows.length});
    if (b.type === "metric") {
      const i = indexOf(src,b.field);
      values.set(b.id,reduceCells(rows.map(row => row[i]),b.aggregate));
    }
  }
  return {values,views,filters};
}

export function pivot(page:DataPage,b:Extract<Block,{type:"pivot"}>) {
  const x = indexOf(page,b.columns), y = indexOf(page,b.rows), i = indexOf(page,b.field);
  const columns = new Set<Cell>();
  const rows = new Map<Cell,Map<Cell,Cell[]>>();
  for (const row of page.rows) {
    columns.add(row[x]);
    if (!rows.has(row[y])) rows.set(row[y],new Map());
    const buckets = rows.get(row[y])!;
    if (!buckets.has(row[x])) buckets.set(row[x],[]);
    buckets.get(row[x])!.push(row[i]);
  }
  return {columns:[...columns],rows:[...rows]};
}
