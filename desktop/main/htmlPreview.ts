import { randomUUID } from "node:crypto";

const ORIGIN = "dbfox-app://preview";
const MAX_BYTES = 1024 * 1024;
const OFFLINE_APP = "<!--dbfox-offline-app-->";

/** Ephemeral display buffers. Files/Artifacts remain the durable source. */
export class HtmlPreviewDocuments {
  private readonly documents = new Map<string, string>();

  create(content: unknown): { id: string; url: string } {
    if (typeof content !== "string" || Buffer.byteLength(content, "utf8") > MAX_BYTES) throw new Error("HTML preview requires a complete document of at most 1 MiB");
    if (this.documents.size >= 8) throw new Error("Close an HTML preview before opening another");
    const id = randomUUID();
    // The dedicated guest Preload provides text-only, user-reviewed feedback.
    this.documents.set(id, content);
    return { id, url: `${ORIGIN}/${id}/index.html` };
  }

  release(id: unknown): void {
    if (typeof id === "string") this.documents.delete(id);
  }

  clear(): void { this.documents.clear(); }

  hasUrl(rawUrl: string): boolean {
    const id = this.identity(rawUrl);
    return id !== null && this.documents.has(id);
  }

  isOfflineApp(rawUrl: string): boolean {
    const id = this.identity(rawUrl);
    return !!id && this.documents.get(id)?.startsWith(OFFLINE_APP) === true;
  }

  handles(rawUrl: string): boolean {
    try { return new URL(rawUrl).protocol === "dbfox-app:" && new URL(rawUrl).hostname === "preview"; }
    catch { return false; }
  }

  private identity(rawUrl: string): string | null {
    try {
      const url = new URL(rawUrl);
      if (!this.handles(rawUrl) || url.username || url.password || url.port || url.search) return null;
      return /^\/([a-f0-9-]{36})\/index\.html$/.exec(url.pathname)?.[1] ?? null;
    } catch { return null; }
  }

  respond(request: Request): Response {
    const id = this.identity(request.url);
    const content = id && this.documents.get(id);
    const headers = {
      "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store",
      "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
      "Permissions-Policy": "camera=(), microphone=(), geolocation=(), display-capture=(), usb=(), serial=(), payment=()",
      "Content-Security-Policy": this.isOfflineApp(request.url) ? [
        "default-src 'none'", "sandbox allow-scripts", "script-src 'unsafe-inline'",
        "style-src 'unsafe-inline'", "img-src data: blob:", "font-src data:", "media-src data: blob:",
        "connect-src 'none'", "frame-src 'none'", "worker-src 'none'", "object-src 'none'",
        "form-action 'none'", "base-uri 'none'", "frame-ancestors 'none'",
      ].join("; ") : [
        "default-src 'none'", "sandbox allow-scripts allow-forms allow-popups",
        "script-src 'unsafe-inline' 'unsafe-eval' http: https:", "script-src-attr 'unsafe-inline'",
        "style-src 'unsafe-inline' http: https:", "img-src data: blob: http: https:",
        "font-src data: http: https:", "media-src data: blob: http: https:",
        "connect-src http: https: ws: wss:", "frame-src http: https:", "worker-src blob:", "object-src 'none'",
        "form-action http: https:", "base-uri 'none'", "frame-ancestors 'none'",
      ].join("; "),
    };
    if (request.method !== "GET" && request.method !== "HEAD") return new Response(null, { status: 405, headers });
    if (!content) return new Response(null, { status: 404, headers });
    return new Response(request.method === "HEAD" ? null : content, { headers });
  }
}
