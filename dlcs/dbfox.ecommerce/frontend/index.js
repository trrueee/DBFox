import { createComparisonReportView } from "./report-view.js";

export function register(extensionHost) {
  const React = globalThis.__DBFOX_EXTENSION_HOST__?.React;
  if (!React) throw new Error("DBFox React runtime is unavailable");
  if (!document.querySelector('link[data-dbfox-dlc="dbfox.ecommerce"]')) {
    const link = document.createElement("link");
    link.rel = "stylesheet"; link.href = new URL("./index.css", import.meta.url).href;
    link.dataset.dbfoxDlc = "dbfox.ecommerce"; document.head.appendChild(link);
  }
  extensionHost.artifactViews.register(createComparisonReportView(React, extensionHost.ui.ResourceIcon));
}

export function deactivate() {
  document.querySelectorAll('link[data-dbfox-dlc="dbfox.ecommerce"]').forEach(link => link.remove());
}
