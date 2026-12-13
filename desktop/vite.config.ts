import { readFileSync } from "node:fs";
import { defineConfig, normalizePath, searchForWorkspaceRoot, type Plugin } from "vite";
import react from "@vitejs/plugin-react";
import path from "node:path";
import productModuleDirs from "../engine/product_modules.json" with { type: "json" };

const productModuleRoots = productModuleDirs.map((directory) =>
  path.resolve(import.meta.dirname, "../dlcs", directory),
);

export function productFrontends(): Plugin {
  const moduleId = "virtual:dbfox-product-frontends";
  const resolvedId = "\0" + moduleId;
  return {
    name: "dbfox-product-frontends",
    resolveId(id) {
      if (id === moduleId) return resolvedId;
    },
    load(id) {
      if (id !== resolvedId) return;
      const entries = productModuleRoots.map((root) => {
        const manifestPath = path.join(root, "manifest.template.json");
        this.addWatchFile(manifestPath);
        const { id: owner, entrypoints } = JSON.parse(readFileSync(manifestPath, "utf8"));
        if (typeof owner !== "string" || typeof entrypoints?.frontend !== "string") {
          throw new Error(`Product module ${root} must declare its ID and frontend entrypoint.`);
        }
        const entrypoint = normalizePath(path.resolve(root, entrypoints.frontend));
        return `[${JSON.stringify(owner)}, () => import(${JSON.stringify(entrypoint)})]`;
      });
      return `export default new Map([\n${entries.join(",\n")}\n]);`;
    },
  };
}

export default defineConfig(({ command }) => ({
  // `.env.local` exists solely for the explicit browser-development entry.
  // Vite eagerly substitutes exposed variables before dead-code elimination,
  // so release builds must not expose the VITE_ namespace at all.
  envPrefix: command === "serve" ? "VITE_" : "DBFOX_RELEASE_CLIENT_",
  // Relative base keeps assets valid under packaged desktop protocols.
  base: "./",

  plugins: [react(), productFrontends()],

  resolve: {
    alias: {
      "@": path.resolve(import.meta.dirname, "./src"),
    },
  },

  clearScreen: false,

  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    fs: {
      allow: [
        searchForWorkspaceRoot(import.meta.dirname),
        ...productModuleRoots.map((root) => path.join(root, "frontend")),
        path.resolve(import.meta.dirname, "../dlcs/dbfox.ecommerce/frontend"),
      ],
    },
    watch: {
    },
  },

  build: {
    // The packaged app serves stylesheets from its own origin under CSP.
    assetsInlineLimit: (assetPath) => assetPath.endsWith(".css") ? false : undefined,
    // The programmatic build also strips crossorigin from packaged custom-
    // protocol assets so the renderer does not depend on HTTP CORS behavior.
    // Note: codeSplitting groups are deliberately NOT set here because
    // manual chunk naming can break ES module resolution under custom
    // protocols, yielding "a is not a function" in production.
  },
}));
