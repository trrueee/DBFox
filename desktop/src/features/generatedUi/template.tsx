import { createElement, useInsertionEffect, type ReactNode, type ChangeEvent, type KeyboardEvent } from "react";
import { Chart } from "./Chart";
import { localId, paint, presentation } from "./appearance";
import { parseFragment, type DefaultTreeAdapterMap } from "parse5";
import { parseExpression } from "vega-expression";
import { expressionInterpreter } from "vega-interpreter";
import { z } from "zod";

const scalar = z.union([z.string().max(4096), z.number().finite(), z.boolean(), z.null()]);
const safeKey = z.string().refine(k => !(k in Object.prototype) && k !== "prototype");
export const record = z.record(safeKey, scalar);
const variable = z.union([scalar, record, z.array(z.union([scalar, record])).max(5000)]);
const expression = z.string().min(1).max(4096);
const name = z.string().regex(/^[a-zA-Z][a-zA-Z0-9_]*$/).refine(s =>
  !(s in Object.prototype) && !["datum", "event", "item", "rows", "i", "PI", "E", "Infinity", "NaN"].includes(s));
const binding = z.strictObject({
  query: z.strictObject({
    database: z.string().min(1).max(256),
    sql: z.string().trim().min(1).max(50000),
    params: z.array(name).max(64).default([]),
  }).optional(),
  delivery: z.enum(["page", "complete", "sample"]).optional(),
  sampleSize: z.int().min(1).max(100000).optional(),
  source: z.int().positive().optional(),
  file: z.string().max(512).regex(/^(?:[\p{L}\p{N}_-][\p{L}\p{N}_. -]*\/)*[\p{L}\p{N}_-][\p{L}\p{N}_. -]*\.(?:json|parquet|arrow|ipc)$/u).optional(),
  version: z.int().positive().optional(),
  fields: z.array(z.string().min(1)).max(12).optional(),
  filters: z.array(z.strictObject({ field: z.string(), bind: name,
    operator: z.enum(["equals", "not_equals", "gt", "gte", "lt", "lte", "contains", "starts_with", "ends_with"]) })).max(16).optional(),
  sort: z.array(z.strictObject({ field: z.string(), direction: z.enum(["asc", "desc"]) })).max(16).optional(),
  measures: z.record(name, z.strictObject({ field: z.string(), op: z.enum(["count", "sum", "avg", "min", "max"]) })).optional(),
});
export type DataSpec = z.infer<typeof binding>;
export const header = z.strictObject({
  title: z.string().trim().min(1).max(160).default("交互视图"),
  height: z.int().min(80).max(1600).optional(),
  libraries: z.array(z.literal("vega")).max(1).optional(),
  display: z.enum(["inline", "panel"]).optional(),
  state: z.record(name, variable).default({}),
  computed: z.record(name, z.union([expression, z.strictObject({
    from: expression, filter: expression.optional(), map: expression.optional(),
    sort: expression.optional(), descending: z.boolean().optional(),
  })])).optional(),
  ...binding.shape,
  sources: z.record(name, binding).optional(),
}).refine(h => {
  const names = [...Object.keys(h.state), ...Object.keys(h.computed ?? {}), ...Object.keys(h.sources ?? {})];
  if (new Set(names).size !== names.length) return false;
  return [h, ...Object.values(h.sources ?? {})].every(b => {
    if (b.query) {
      return !b.file && !b.source && !b.version && !b.filters && !b.sort && !b.measures && !b.sampleSize
        && (!b.delivery || b.delivery === "complete") && b.fields?.length && new Set(b.fields).size === b.fields.length
        && new Set(b.query.params).size === b.query.params.length
        && b.query.params.every(k => scalar.safeParse(h.state[k]).success);
    }
    if (!b.file && !b.source) return b === h && !b.fields && !b.version && !b.filters && !b.sort && !b.measures && !b.delivery && !b.sampleSize;
    const file = b.file && !b.file.endsWith(".json");
    if (b.delivery === "sample" ? !file || !b.sampleSize : b.sampleSize !== undefined) return false;
    const fields = b.fields;
    return !!fields && (fields.length > 0 || (file && Object.keys(b.measures ?? {}).length > 0)) && !!b.source === !!b.version && !(b.file && b.source)
      && new Set(fields).size === fields.length
      && (!b.measures || (file && Object.keys(b.measures).every(k => !fields.includes(k))))
      && (!b.filters || ((file || b.source) && b.filters.every(f => (fields.includes(f.field) || file) && scalar.safeParse(h.state[f.bind]).success)))
      && (!b.sort || ((file || b.source) && b.sort.every(f => fields.includes(f.field) || Object.hasOwn(b.measures ?? {}, f.field))));
  });
});
export type Header = z.infer<typeof header>;
export type State = Header["state"];
export type Values = Record<string, z.infer<typeof scalar>>;
export function queryValues(spec: DataSpec, state: State): Values {
  return Object.fromEntries((spec.query?.params ?? []).map(k => [k, scalar.parse(state[k])]));
}

export function inputKey(spec: DataSpec, state: State) {
  return JSON.stringify(spec.query ? queryValues(spec, state) : parameters(spec, state));
}

export function parameters(spec: DataSpec, state: State) {
  return (spec.filters ?? []).map(({field, operator, bind}) => ({field, operator, value: state[bind] as Values[string]}));
}

type Node = DefaultTreeAdapterMap["childNode"];
type Ast = ReturnType<typeof parseExpression>;
export class NumericBindingError extends Error {}

function finiteNumber(value: unknown) {
  const n = Number(value);
  if (!Number.isFinite(n)) throw new NumericBindingError();
  return n;
}

const functions = { abs: Math.abs, min: Math.min, max: Math.max, floor: Math.floor, ceil: Math.ceil,
  pow: Math.pow, sqrt: Math.sqrt, sin: Math.sin, cos: Math.cos, round: Math.round, log: Math.log,
  number: Number, fixed: (n: number, digits: number) => finiteNumber(n).toFixed(digits),
  append: (list: unknown[], item: unknown) => [...list, item],
  remove: (list: unknown[], item: unknown) => list.filter(entry => entry !== item),
  format: (n: number) => finiteNumber(n).toLocaleString(), len: (a: string | unknown[]) => a.length,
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
      // Only fixed fields of a record, never computed property chains.
      const p = node.property;
      const key = !node.computed && p.type === "Identifier" ? p.name :
        node.computed && p.type === "Literal" ? p.value : null;
      if (node.object.type === "Identifier" && safeKey.safeParse(key).success) return check(node.object);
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
    case "ObjectExpression":
      for (const p of node.properties) {
        if (p.type !== "Property" || p.computed) throw Error();
        const key = p.key.type === "Identifier" ? p.key.name : p.key.type === "Literal" ? p.key.value : null;
        if (!safeKey.safeParse(key).success
          || p.value.type === "AssignmentPattern" || p.value.type === "ArrayPattern" || p.value.type === "ObjectPattern"
          || p.value.type === "RestElement") throw Error();
        check(p.value);
      }
      return;
    case "ArrayExpression":
      for (const a of node.elements) {
        if (!a || a.type === "SpreadElement") throw Error();
        check(a);
      }
      return;
  }
  throw Error("不支持的表达式");
}

const tags = new Set(("section div span header footer article aside figure figcaption h1 h2 h3 h4 p strong b i em small " +
  "br hr ul ol li dl dt dd code pre label input select option button output meter progress details summary " +
  "blockquote mark sub sup kbd time abbr img fieldset legend table thead tbody tfoot tr th td caption " +
  "svg g path rect circle ellipse line polyline polygon text tspan title desc defs linearGradient radialGradient stop clipPath").split(" "));
const attrs = new Set(("x y x1 x2 y1 y2 dx dy r rx ry cx cy width height points d viewBox transform opacity " +
  "strokeWidth strokeLinecap strokeLinejoin strokeDasharray textAnchor dominantBaseline fontSize fontWeight " +
  "offset stopColor stopOpacity gradientUnits gradientTransform fx fy fillOpacity strokeOpacity clipPath fillRule " +
  "preserveAspectRatio fill stroke min max step placeholder value title aria-label aria-pressed colspan rowspan").split(" "));
const classes = new Set(["row", "grid", "stack", "panel", "muted", "metric", "accent", "spread", "center"]);
const camel = (key: string) => key === "viewbox" ? "viewBox" : key.startsWith("aria-") ? key :
  key.replace(/-([a-z])/g, (_, c: string) => c.toUpperCase()).replace("colspan", "colSpan").replace("rowspan", "rowSpan");

export class CollectionBindingError extends Error {}

// Keep the host CSP intact. Each mounted document owns its sanitized rules;
// generated attributes and row keys never become selectors.
function TemplateRules({ rules }: { rules: string }) {
  useInsertionEffect(() => {
    const sheet = new CSSStyleSheet();
    sheet.replaceSync(rules);
    document.adoptedStyleSheets = [...(document.adoptedStyleSheets ?? []), sheet];
    return () => {
      document.adoptedStyleSheets = document.adoptedStyleSheets.filter(item => item !== sheet);
    };
  }, [rules]);
  return null;
}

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
  return (state: State, rows: Values[], change: (patch: State) => void,
          ask?: (text: string) => void, computed?: Header["computed"], prefix = "gui", sources: Record<string, Values[]> = {}, invalid?: () => void) => {
    const vars = Object.fromEntries(Object.entries(state).map(([k, v]) => ["$" + k, v]));
    const params: Record<string, unknown> = { ...vars, $rows: rows };
    for (const [key, data] of Object.entries(sources)) params["$" + key] = data;
    for (const [key, expression] of Object.entries(computed ?? {})) {
      if (typeof expression === "string") {
        params["$" + key] = variable.parse(evaluate(expression, undefined, params));
        continue;
      }
      const input = evaluate(expression.from, undefined, params);
      if (!Array.isArray(input)) throw Error();
      const projected = input.flatMap((datum, i) => {
        const scope = { ...params, $i: i };
        if (expression.filter && !evaluate(expression.filter, datum, scope)) return [];
        const value = expression.map ? variable.parse(evaluate(expression.map, datum, scope)) : datum;
        const order = expression.sort ? scalar.parse(evaluate(expression.sort, value, scope)) : i;
        return [{ value, order }];
      });
      if (expression.sort) projected.sort((a, b) => (expression.descending ? -1 : 1) *
        (typeof a.order === "number" && typeof b.order === "number" ? a.order - b.order :
          String(a.order).localeCompare(String(b.order))));
      params["$" + key] = projected.map(entry => entry.value);
    }
    const styles = new Map<string, string>();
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
        if (!Array.isArray(list)) throw new CollectionBindingError();
        const ids = new Set<string>();
        return list.map((row, n) => {
          const field = a["data-key"];
          const id = field ? scalar.parse(row?.[safeKey.parse(field)]) : n;
          const token = JSON.stringify(id);
          if (id === null || ids.has(token)) throw Error();
          ids.add(token);
          return visit(node, key + "." + token, row, n, true);
        });
      }
      if (a["data-if"] && !expr(a["data-if"])) return null;
      const props: Record<string, unknown> = { key };
      const svg = node.namespaceURI.endsWith("svg");
      if (!svg && tag === "title") return null;
      if (svg && a.id) props.id = localId(prefix, a.id);
      if (a.style || a[":style"]) {
        const allowed = presentation(String(a[":style"] ? value(a[":style"]) : a.style));
        const rule = Object.entries(allowed).map(([property, val]) => property + ":" + val).join(";");
        if (rule) {
          const id = styles.get(rule) ?? prefix.replace(/[^A-Za-z0-9_-]/g, "") + "-" + styles.size;
          styles.set(rule, id);
          props["data-gui-rule"] = id;
        }
      }
      if (tag === "img") {
        if (!/^data:image\/(png|jpeg|webp|gif);base64,[a-z0-9+/]+=*$/i.test(a.src)) return null;
        props.src = a.src;
        props.alt = a.alt ?? "";
      }
      if (tag === "figure" && a["data-chart"]) {
        const target = a["data-select"], field = a["data-field"];
        const caption = node.childNodes.find(child => "tagName" in child && child.tagName === "figcaption");
        return createElement(Chart, { key, spec: a["data-chart"], label: a["aria-label"] || "统计图",
          caption: caption && visit(caption, key + ".caption", datum, i),
          data: expr(a["data-values"] || "rows"),
          onPick: target && Object.hasOwn(state, target) && safeKey.safeParse(field).success ? row => {
            const picked = scalar.safeParse(row[field]);
            if (picked.success) change({ [target]: picked.data });
          } : undefined });
      }
      if (a.class) props.className = a.class.split(/\s+/).filter(c => classes.has(c)).map(c => "gui-" + c).join(" ");
      for (const [k, raw] of Object.entries(a)) {
        const dynamic = k.startsWith(":");
        const attr = camel(dynamic ? k.slice(1) : k);
        if (!attrs.has(attr)) continue;
        const v = dynamic ? value(raw) : raw;
        if (["fill", "stroke", "stopColor", "clipPath"].includes(attr)) {
          props[attr] = paint(prefix, String(v));
          continue;
        }
        if (attr === "value" && tag !== "option" && tag !== "meter" && tag !== "progress") continue;
        props[attr] = v;
      }
      if (tag === "input" || tag === "select") {
        const match = /^([a-zA-Z]\w*)(?:(\[\])?\.([^.]+))?$/.exec(a["data-bind"]);
        if (!match || !Object.hasOwn(state, match[1])) throw Error();
        const [, field, many, prop] = match;
        const root = state[field];
        const index = many && Array.isArray(root) ? root.findIndex(entry => entry === datum) : -1;
        const entry = many && Array.isArray(root) ? root[index] : root;
        const obj = entry && typeof entry === "object" && !Array.isArray(entry) ? entry : null;
        if (prop && (!obj || !Object.hasOwn(obj, prop))) throw Error();
        const current = scalar.parse(prop && obj ? obj[prop] : entry);
        const type = tag === "input" ? a.type || "text" : "select";
        if (tag === "input") {
          if (!["number", "text", "checkbox", "radio", "range", "date", "month", "time", "color"].includes(type)) throw Error();
          props.type = type;
          props.autoComplete = "off";
          props.maxLength = 4096;
        }
        if (type === "checkbox") props.checked = Boolean(current);
        else if (type === "radio") props.checked = current === a.value;
        else props.value = current ?? "";
        props.onChange = (e: ChangeEvent<HTMLInputElement>) => {
          const el = e.currentTarget;
          const next = type === "checkbox" ? el.checked : type === "radio" ? a.value :
            ["range", "number"].includes(type) && el.value !== "" ? Number(el.value) : el.value;
          const updated = prop && obj ? { ...obj, [prop]: next } : next;
          change({ [field]: many && Array.isArray(root) ? root.map((r, j) => j === index ? updated : r) : updated });
        };
      }
      if (tag === "button" || svg) {
        if (!svg) props.type = "button";
        const target = a["data-set"];
        let action: (() => void) | undefined;
        if (a["data-update"] || (target && Object.hasOwn(state, target))) {
          action = () => {
            try {
              const patch = z.record(name, variable).parse(a["data-update"] ? expr(a["data-update"]) :
                { [target]: expr(a["data-value"]) });
              if (!Object.keys(patch).every(k => Object.hasOwn(state, k))) throw Error();
              change(patch);
            } catch { invalid?.(); }
          };
        } else if (ask && a["data-ask"]) action = () => ask(a["data-ask"]);
        if (action) {
          props.onClick = action;
          if (svg) {
            props.tabIndex = 0;
            props.role = "button";
            props.onKeyDown = (e: KeyboardEvent) => {
              if (e.key === "Enter" || e.key === " ") { e.preventDefault(); action(); }
            };
          }
        } else if (!svg) props.disabled = true;
      }
      if (["input", "img", "br", "hr"].includes(tag)) return createElement(tag, props);
      const children = a["data-text"] ? String(value(a["data-text"]) ?? "") :
        node.childNodes.map((child, n) => visit(child, key + "." + n, datum, i));
      return createElement(tag, props, children);
    }
    const content = tree.childNodes.map((n, i) => visit(n, String(i)));
    if (styles.size) {
      const rules = Array.from(styles, ([rule, id]) => `[data-gui-rule="${id}"]{${rule}}`).join("\n");
      content.push(<TemplateRules key="rules" rules={rules} />);
    }
    return content;
  };
}
