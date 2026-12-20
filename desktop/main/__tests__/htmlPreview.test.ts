import { describe, expect, it } from "vitest";
import { HtmlPreviewDocuments } from "../htmlPreview";

describe("HTML preview document boundary", () => {
  it("separates generated app scripts from external resources and nested frames", () => {
    const documents = new HtmlPreviewDocuments();
    const { url } = documents.create("<!--dbfox-offline-app-->\n<script>document.title='app'</script>");
    const policy = documents.respond(new Request(url)).headers.get("Content-Security-Policy")!;
    expect(documents.isOfflineApp(url)).toBe(true);
    expect(policy).toContain("sandbox allow-scripts");
    expect(policy).toContain("connect-src 'none'");
    expect(policy).toContain("frame-src 'none'");
    expect(policy).not.toMatch(/https?:|allow-popups|allow-same-origin|unsafe-eval/);
  });
  it("serves only leased documents on a distinct origin without privileged resources", async () => {
    const documents = new HtmlPreviewDocuments();
    const created = documents.create('<style>h1{color:blue}</style><h1>成果</h1><script>window.rendered=true</script>');
    expect(new URL(created.url).hostname).toBe("preview");
    const response = documents.respond(new Request(created.url));
    expect(response.status).toBe(200);
    expect(await response.text()).toContain("window.rendered=true");
    const csp = response.headers.get("Content-Security-Policy")!;
    expect(csp).toContain("sandbox allow-scripts");
    expect(csp).not.toContain("allow-same-origin");
    expect(csp).toContain("frame-ancestors 'none'");
    for (const directive of ["connect-src http: https: ws: wss:", "frame-src http: https:", "form-action http: https:", "base-uri 'none'", "object-src 'none'"]) expect(csp).toContain(directive);
    expect(csp).not.toContain("127.0.0.1");
    expect(response.headers.get("Cache-Control")).toBe("no-store");
    expect(documents.hasUrl(created.url)).toBe(true);
    expect(documents.hasUrl("dbfox-app://localhost/index.html")).toBe(false);
    documents.release(created.id);
    expect(documents.respond(new Request(created.url)).status).toBe(404);
  });

  it("bounds buffers and validates origins, paths and methods without filesystem reads", () => {
    const documents = new HtmlPreviewDocuments();
    expect(() => documents.create(42)).toThrow();
    expect(() => documents.create("字".repeat(400_000))).toThrow(/1 MiB/);
    const created = documents.create("<p>one</p>");
    expect(documents.hasUrl(created.url.replace("preview", "user@preview"))).toBe(false);
    for (const url of ["dbfox-app://preview/missing/index.html", created.url + "?file=secret"]) {
      expect(documents.respond(new Request(url)).status).toBe(404);
    }
    expect(documents.respond(new Request(created.url, { method: "POST" })).status).toBe(405);
    for (let i = 1; i < 8; i++) documents.create("<p>one</p>");
    expect(() => documents.create("<p>overflow</p>")).toThrow(/Close/);
    documents.clear();
    expect(documents.hasUrl(created.url)).toBe(false);
    expect(() => documents.create("<p>new</p>")).not.toThrow();
  });
});
