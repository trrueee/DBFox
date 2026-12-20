import { createElement, type ReactNode, type ChangeEvent } from "react";
import { parseFragment, type DefaultTreeAdapterMap } from "parse5";
import { parseExpression } from "vega-expression";
import { expressionInterpreter } from "vega-interpreter";
import { z } from "zod";

const scalar = z.union([z.string().max(4096), z.number().finite(), z.boolean(), z.null()]);
const name = z.string().regex(/^[a-zA-Z][a-zA-Z0-9_]*$/).refine(s =>
  !(s in Object.prototype) && !["datum", "event", "item", "rows", "i", "PI", "E", "Infinity", "NaN"].includes(s));
export const header = z.strictObject({
  title: z.string().trim().min(1).max(160),
  state: z.record(name, scalar).default({}),
  computed: z.record(name, z.string().min(1).max(4096)).optional(),
  source: z.int().positive().optional(),
  file: z.string().max(512).regex(/^(?:[\p{L}\p{N}_-][\p{L}\p{N}_. -]*\/)*[\p{L}\p{N}_-][\p{L}\p{N}_. -]*\.json$/u).optional(),
  version: z.int().positive().optional(),
  fields: z.array(z.string().min(1)).min(1).max(12).optional(),
  filters: z.array(z.strictObject({ field: z.string(), bind: name,
    operator: z.enum(["equals", "not_equals", "gt", "gte", "lt", "lte", "contains", "starts_with", "ends_with"]) })).max(16).optional(),
  sort: z.array(z.strictObject({ field: z.string(), direction: z.enum(["asc", "desc"]) })).max(16).optional(),
}).refine(h => !!h.source === !!h.version && !(h.file && h.source) && !!(h.file || h.source) === !!h.fields
  && !Object.keys(h.computed ?? {}).some(k => Object.hasOwn(h.state, k))
  && (!h.filters || (!!h.source && h.filters.every(f => h.fields?.includes(f.field) && Object.hasOwn(h.state, f.bind))))
  && (!h.sort || (!!h.source && h.sort.every(f => h.fields?.includes(f.field))))
  && (!h.fields || new Set(h.fields).size === h.fields.length));
export type Header = z.infer<typeof header>;
export type Values = Header["state"];
type Node = DefaultTreeAdapterMap["childNode"];
type Ast = ReturnType<typeof parseExpression>;
const functions = { abs: Math.abs, min: Math.min, max: Math.max, floor: Math.floor, ceil: Math.ceil,
  pow: Math.pow, sqrt: Math.sqrt, sin: Math.sin, cos: Math.cos, round: Math.round, log: Math.log,
  number: Number, fixed: (n: number, digits: number) => Number(n).toFixed(digits),
  format: (n: number) => Number(n).toLocaleString(), len: (a: string | unknown[]) => a.length,
  sum: (rows: Values[], field: string) => rows.reduce((total, row) => {
    const n = row[field];
    if (typeof n !== "number") throw Error("Expected a numeric field");
    return total + n;
  }, 0) };

function check(node: Ast): void {
  switch (node.type) {
    case "Literal":
      if (node.value === null || ["string", "number", "boolean"].includes(typeof node.value)) return;
      break;
    case "Identifier":
      if (!(node.name in Object.prototype) && !["event", "item"].includes(node.name)) return;
      break;
    case "MemberExpression": {
      // Only a single literal field access on a row, never computed property chains.
      const p = node.property;
      const key = !node.computed && p.type === "Identifier" ? p.name :
        node.computed && p.type === "Literal" ? p.value : null;
      if (node.object.type === "Identifier" && node.object.name === "datum"
        && typeof key === "string" && !(key in Object.prototype) && key !== "prototype") return;
      break;
    }
    case "CallExpression":
      if (node.callee.type === "Identifier" && Object.hasOwn(functions, node.callee.name)) {
        for (const a of node.arguments) {
          if (a.type === "SpreadElement") throw Error();
          check(a);
        }
        return;
      }
      break;
    case "ConditionalExpression": check(node.test); check(node.consequent); check(node.alternate); return;
    case "LogicalExpression": case "BinaryExpression":
      if (node.left.type === "PrivateIdentifier" || ["instanceof", "in"].includes(node.operator)) break;
      check(node.left); check(node.right); return;
    case "UnaryExpression":
      if (["!", "-", "+", "~"].includes(node.operator)) return check(node.argument);
      break;
    case "ArrayExpression":
      for (const a of node.elements) {
        if (!a || a.type !== "Literal") throw Error();
        check(a);
      }
      return;
  }
  throw Error("不支持的表达式");
}

const tags = new Set(("section div span header footer article aside figure figcaption h1 h2 h3 h4 p strong b i em small " +
  "br hr ul ol li dl dt dd code pre label input select option button output meter progress details summary " +
  "table thead tbody tfoot tr th td caption svg g path rect circle ellipse line polyline polygon text tspan title desc").split(" "));
const attrs = new Set(("x y x1 x2 y1 y2 dx dy r rx ry cx cy width height points d viewBox transform opacity " +
  "strokeWidth strokeLinecap strokeLinejoin strokeDasharray textAnchor dominantBaseline fontSize fontWeight " +
  "preserveAspectRatio fill stroke min max step placeholder value title aria-label colspan rowspan").split(" "));
const classes = new Set(["row", "grid", "stack", "panel", "muted", "metric", "accent", "spread", "center"]);
const colors = /^[a-z]+$|^#[a-f0-9]{3,8}$/i;
const camel = (key: string) => key === "viewbox" ? "viewBox" : key === "aria-label" ? key :
  key.replace(/-([a-z])/g, (_, c: string) => c.toUpperCase()).replace("colspan", "colSpan").replace("rowspan", "rowSpan");

export function compileTemplate(html: string) {
  const tree = parseFragment(html);
  const cache = new Map<string, (row: unknown, params: object) => unknown>();
  function evaluate(text: string, datum: unknown, params: object) {
    let fn = cache.get(text);
    if (!fn) {
      const ast = parseExpression(text);
      check(ast);
      fn = expressionInterpreter.parameter({ functions }, { ast }) as (d: unknown, p: object) => unknown;
      cache.set(text, fn);
    }
    return fn(datum, params);
  }
  return (state: Values, rows: Values[], change: (key: string, value: Values[string]) => void,
          ask?: (text: string) => void, computed?: Header["computed"]) => {
    const vars = Object.fromEntries(Object.entries(state).map(([k, v]) => ["$" + k, v]));
    const params: Record<string, unknown> = { ...vars, $rows: rows };
    for (const [key, expression] of Object.entries(computed ?? {})) {
      params["$" + key] = scalar.parse(evaluate(expression, undefined, params));
    }
    let count = 0;
    let chars = 0;
    function visit(node: Node, key: string, datum?: unknown, i = 0, repeated = false): ReactNode {
      if (++count > 5000) throw Error("界面过大，请减少每页内容");
      if (node.nodeName === "#text" && "value" in node) return node.value;
      if (!("tagName" in node) || !tags.has(node.tagName)) return null;
      const tag = node.tagName;
      const a = Object.fromEntries(node.attrs.map(attr => [attr.name, attr.value]));
      const expr = (s: string) => evaluate(s, datum, { ...params, $i: i });
      const value = (s: string) => {
        const v = scalar.parse(expr(s));
        if ((chars += String(v).length) > 200000) throw Error();
        return v;
      };
      if (a["data-each"] && !repeated) {
        const list = expr(a["data-each"]);
        if (!Array.isArray(list)) throw Error();
        return list.map((row, n) => visit(node, key + "." + n, row, n, true));
      }
      if (a["data-if"] && !expr(a["data-if"])) return null;
      const props: Record<string, unknown> = { key };
      if (a.class) props.className = a.class.split(/\s+/).filter(c => classes.has(c)).map(c => "gui-" + c).join(" ");
      for (const [k, raw] of Object.entries(a)) {
        const dynamic = k.startsWith(":");
        const attr = camel(dynamic ? k.slice(1) : k);
        if (!attrs.has(attr)) continue;
        const v = dynamic ? value(raw) : raw;
        if ((attr === "fill" || attr === "stroke") && !colors.test(String(v))) continue;
        if (attr === "value" && tag !== "option" && tag !== "meter" && tag !== "progress") continue;
        props[attr] = v;
      }
      if (tag === "input" || tag === "select") {
        const field = a["data-bind"];
        const type = a.type || "text";
        if (!field || !Object.hasOwn(state, field)) throw Error();
        if (tag === "input") {
          if (!["number", "text", "checkbox", "range", "date", "color"].includes(type)) throw Error();
          props.type = type;
          props.autoComplete = "off";
          props.maxLength = 4096;
        }
        const box = tag === "input" && type === "checkbox";
        if (box) props.checked = Boolean(state[field]);
        else props.value = state[field] ?? "";
        props.onChange = (e: ChangeEvent<HTMLInputElement>) => {
          const el = e.currentTarget;
          change(field, box ? el.checked : ["range", "number"].includes(type) && el.value !== ""
            ? Number(el.value) : el.value);
        };
      }
      if (tag === "button") {
        props.type = "button";
        const target = a["data-set"];
        if (target && Object.hasOwn(state, target)) {
        const next = value(a["data-value"]);
        props.onClick = () => change(target, next);
        } else if (ask && a["data-ask"]) props.onClick = () => ask(a["data-ask"]);
        else props.disabled = true;
      }
      if (["input", "br", "hr"].includes(tag)) return createElement(tag, props);
      const children = a["data-text"] ? String(value(a["data-text"]) ?? "") :
        node.childNodes.map((child, n) => visit(child, key + "." + n, datum, i));
      return createElement(tag, props, children);
    }
    return tree.childNodes.map((n, i) => visit(n, String(i)));
  };
}
