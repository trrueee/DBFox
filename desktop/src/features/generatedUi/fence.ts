export type Block = { app: boolean; offset: number; end: number; raw: string; streaming: boolean };

// The Markdown parser owns block boundaries. Only complete lines participate
// while tokens arrive. A closing fence alone never authorizes side effects.
export function readBlock(source: string, offset: number, end: number, streaming: boolean): Block | null {
  const slice = source.slice(offset, end);
  const prefix = /^```dbfox-(ui|app)\r?\n/.exec(slice);
  if (!prefix || (offset && source[offset - 1] !== "\n")) return null;
  const body = slice.slice(prefix[0].length);
  const close = /\r?\n```[ \t]*\r?$/.exec(body);
  if (!close && (!streaming || source.slice(end).trim())) return null;
  const raw = close ? body.slice(0, close.index) : body.slice(0, body.lastIndexOf("\n") + 1);
  if (!raw.includes("\n") && !streaming) return null;
  return { raw, offset, end, streaming, app: prefix[1] === "app" };
}
