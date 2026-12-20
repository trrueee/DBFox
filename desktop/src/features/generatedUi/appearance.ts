import type { CSSProperties } from "react";

// No URLs, arbitrary custom properties, positioning or selectors. Layout
// remains inside the document's paint containment, even for generated SVG.
const properties = new Set((
  "display flex flex-direction flex-wrap flex-grow flex-shrink flex-basis align-items align-self align-content " +
  "justify-content justify-items justify-self grid-template-columns grid-template-rows grid-row grid-column " +
  "gap column-gap row-gap width min-width max-width height min-height max-height aspect-ratio " +
  "padding padding-block padding-inline margin margin-block margin-inline text-align line-height " +
  "font-size font-weight font-style letter-spacing white-space overflow-wrap color background-color " +
  "border border-top border-bottom border-left border-right border-radius border-color opacity"
).split(" "));
const allowedFunctions = new Set(["repeat", "minmax", "min", "max", "clamp", "rgb", "rgba", "hsl", "hsla"]);
const tokens = /var\(--(?:color-(?:primary|primary-soft|success|warning|danger|text-primary|text-secondary|text-muted)|line-subtle|surface-raised|control-bg-subtle)\)/g;

export function presentation(text: string): CSSProperties {
  const style: Record<string, string> = {};
  for (const entry of text.split(";")) {
    const [key, value, extra] = entry.split(":").map(part => part.trim());
    if (!properties.has(key) || !value || extra !== undefined) continue;
    const plain = value.replace(tokens, "token");
    if (!/^[a-z0-9#.,%() /-]+$/i.test(plain)
      || [...plain.matchAll(/([\w-]+)\s*\(/g)].some(m => !allowedFunctions.has(m[1]))) continue;
    style[key.replace(/-([a-z])/g, (_, c: string) => c.toUpperCase())] = value;
  }
  return style;
}

export function localId(prefix: string, value: string) {
  return /^[a-zA-Z][\w-]*$/.test(value) ? prefix + "-" + value : undefined;
}

export function paint(prefix: string, value: string) {
  const ref = /^url\(#([a-zA-Z][\w-]*)\)$/.exec(value);
  if (ref) return "url(#" + localId(prefix, ref[1]) + ")";
  if (/^[a-z]+$|^#[a-f0-9]{3,8}$/i.test(value)) return value;
  return presentation("color:" + value).color;
}
