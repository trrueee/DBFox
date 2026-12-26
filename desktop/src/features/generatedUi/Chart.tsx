import { useEffect, useRef, useState, type ReactNode } from "react";
import { expressionInterpreter } from "vega-interpreter";
import { z } from "zod";
import type { View } from "vega";
import type { TopLevelSpec } from "vega-lite";

// Translate only field encodings. Expressions, transforms, loaders and
// signals from untrusted Vega specs never reach the compiler.
const field = z.string().min(1).max(256).refine(s => !(s in Object.prototype) &&
  s !== "prototype" && !/[.[\]\\]/.test(s));
const channel = z.strictObject({
  field, type: z.enum(["quantitative", "nominal", "ordinal", "temporal"]),
  title: z.string().optional(), aggregate: z.enum(["sum", "mean", "median", "min", "max", "count"]).optional(),
  sort: z.enum(["ascending", "descending"]).optional(),
  timeUnit: z.enum(["year", "yearmonth", "month", "day", "date", "hours"]).optional(),
});
const schema = z.strictObject({
  mark: z.enum(["bar", "line", "area", "point", "circle", "rect", "tick", "rule", "arc"]),
  height: z.int().min(64).max(800).default(220),
  encoding: z.partialRecord(z.enum(["x", "y", "color", "size", "theta", "shape", "detail", "opacity"]), channel),
});
type Props = { spec: string; data: unknown; label: string; caption?: ReactNode; onPick?: (row: Record<string, unknown>) => void };
function records(data: unknown) {
  if (!Array.isArray(data)) throw Error();
  return data.map(row => {
    if (!row || typeof row !== "object" || Array.isArray(row)) throw Error();
    return Object.fromEntries(Object.entries(row).filter(([k]) => field.safeParse(k).success));
  });
}

export function Chart({ spec, data, label, onPick, caption }: Props) {
  const root = useRef<HTMLDivElement>(null);
  const latest = useRef({ data, onPick });
  const view = useRef<View | null>(null);
  const [ready, setReady] = useState("");
  const [failed, fail] = useState(false);
  useEffect(() => { latest.current = { data, onPick }; }, [data, onPick]);
  useEffect(() => {
    const current = view.current;
    if (!current) return;
    try {
      void current.data("source", records(data)).runAsync().then(() => {
        if (current === view.current) fail(false);
      }, () => { if (current === view.current) fail(true); });
    } catch { queueMicrotask(() => { if (current === view.current) fail(true); }); }
  }, [data]);
  useEffect(() => {
    const target = root.current;
    if (!target) return;
    let disposed = false;
    let resize: ResizeObserver | undefined;
    let revision = 0;
    const mount = async (version: number) => {
      const [vega, lite] = await Promise.all([import("vega"), import("vega-lite")]);
      if (disposed || version !== revision) return;
      const config = schema.parse(JSON.parse(spec));
      const style = getComputedStyle(target);
      const color = (name: string) => style.getPropertyValue("--" + name).trim();
      const axisColor = color("color-text-secondary");
      // The Dock can resize independently of the browser window.
      let width = target.clientWidth || 300;
      const chart = lite.compile({ ...config, width, data: { name: "source" },
        autosize: { type: "fit-x", contains: "padding", resize: true },
        config: { background: "transparent", view: { stroke: null }, mark: { color: color("color-primary") },
          axis: { labelColor: axisColor, titleColor: axisColor, gridColor: color("line-subtle"), domain: false },
          legend: { labelColor: axisColor, titleColor: axisColor } },
      } as TopLevelSpec).spec;
      const deny = async (): Promise<never> => { throw Error("External resources disabled"); };
      const current = new vega.View(vega.parse(chart, undefined, { ast: true }), {
        container: target, renderer: "svg", expr: expressionInterpreter, hover: true,
        loader: { ...vega.loader(), load: deny, sanitize: deny },
      });
      view.current = current;
      current.addEventListener("click", (_, item) => {
        if (item?.datum && current === view.current) latest.current.onPick?.(item.datum);
      });
      await current.data("source", records(latest.current.data)).runAsync();
      if (disposed || current !== view.current) return;
      fail(false);
      setReady(spec);
      resize = new ResizeObserver(() => {
        if (current !== view.current || !target.clientWidth || width === target.clientWidth) return;
        width = target.clientWidth;
        void current.width(width).resize().runAsync().catch(() => { if (current === view.current) fail(true); });
      });
      resize.observe(target);
    };
    const start = () => {
      resize?.disconnect();
      view.current?.finalize();
      view.current = null;
      const version = ++revision;
      void mount(version).catch(() => { if (!disposed && version === revision) fail(true); });
    };
    start();
    const theme = new MutationObserver(start);
    theme.observe(document.documentElement, { attributes: true, attributeFilter: ["class", "data-theme"] });
    return () => {
      disposed = true;
      theme.disconnect();
      resize?.disconnect();
      view.current?.finalize();
      view.current = null;
    };
  }, [spec]);
  return <figure className="gui-chart" aria-label={label}>
    <div ref={root} role="img" aria-label={label} hidden={failed} />
    {!failed && ready === spec && caption}
    {!failed && ready !== spec && <figcaption role="status">正在绘图…</figcaption>}
    {failed && <figcaption role="status">图表配置或数据不可用。请检查 data-values 是否为记录数组。
      data-chart 仅支持 mark、height 和 encoding。通道可用 field、type、字符串 title、aggregate、sort 和 timeUnit。
      需要 tooltip、scale 或 legend 配置时可使用 dbfox-app。</figcaption>}
  </figure>;
}
