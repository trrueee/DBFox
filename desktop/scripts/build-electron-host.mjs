import { build } from "vite";

const shared = {
  configFile: false,
  logLevel: "warn",
  publicDir: false,
};

await build({
  ...shared,
  ssr: {
    // The staged Electron application is intentionally dependency-free. Keep
    // updater implementation details inside the trusted Main bundle rather
    // than shipping the renderer's entire production dependency graph.
    noExternal: true,
  },
  build: {
    outDir: "dist-electron/main",
    emptyOutDir: true,
    target: "node22",
    ssr: "main/index.ts",
    rollupOptions: {
      external: ["electron"],
      output: { entryFileNames: "index.js", format: "es" },
    },
  },
});

// Sandboxed Preloads can require Electron, but cannot load local CommonJS chunks.
// Build each entry separately so shared contracts are inlined into both bundles.
for (const entry of ["index", "browser"]) await build({
  ...shared,
  build: {
    outDir: "dist-electron/preload",
    emptyOutDir: entry === "index",
    target: "node22",
    lib: {
      entry: `preload/${entry}.ts`,
      formats: ["cjs"],
      fileName: () => `${entry}.cjs`,
    },
    rollupOptions: {
      external: ["electron"],
    },
  },
});

console.log("  ✓ Built Electron Main and sandboxed Preload host bundles");
