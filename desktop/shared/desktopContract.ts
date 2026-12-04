export const DESKTOP_CHANNELS = Object.freeze({
  getEngineConfig: "dbfox:engine:get-config",
  getEngineStatus: "dbfox:engine:get-status",
  restartEngine: "dbfox:engine:restart",
  engineState: "dbfox:engine-state",
  windowIsMaximized: "dbfox:window:is-maximized",
  windowMinimize: "dbfox:window:minimize",
  windowToggleMaximize: "dbfox:window:toggle-maximize",
  windowClose: "dbfox:window:close",
  windowState: "dbfox:window-state",
  htmlPreviewCreate: "dbfox:preview:create",
  htmlPreviewRelease: "dbfox:preview:release",
  browserOpen: "dbfox:browser:open",
  browserPlace: "dbfox:browser:place",
  browserCommand: "dbfox:browser:command",
  browserClose: "dbfox:browser:close",
  browserRetainTabs: "dbfox:browser:retain-tabs",
  browserState: "dbfox:browser:state",
  browserNewTab: "dbfox:browser:new-tab",
  browserShortcut: "dbfox:browser:shortcut",
  browserFeedback: "dbfox:browser:feedback",
  pickProjectFolder: "dbfox:files:pick-project-folder",
  pickFile: "dbfox:files:pick-file",
  readPickedFile: "dbfox:files:read-picked-file",
  listProjectFolder: "dbfox:files:list-project-folder",
  readProjectFile: "dbfox:files:read-project-file",
  pickDlcPackage: "dbfox:files:pick-dlc-package",
  saveExternalImage: "dbfox:files:save-external-image",
  openExternalHttps: "dbfox:shell:open-external-https",
  openDiagnosticLogs: "dbfox:shell:open-diagnostic-logs",
  exportDiagnosticBundle: "dbfox:diagnostics:export-bundle",
  getLaunchRecoveryStatus: "dbfox:lifecycle:get-recovery-status",
  getUpdateConfiguration: "dbfox:update:get-configuration",
  checkForUpdate: "dbfox:update:check",
  installPendingUpdate: "dbfox:update:install-pending",
});

export type EngineStartupState = "starting" | "restarting" | "ready" | "failed" | "stopped";

export interface EngineStartupStatus {
  computerStopShortcut?: boolean;
  state: EngineStartupState;
  error: string | null;
  stage: string | null;
  generation: number;
  restartCount: number;
  failure: {
    code: string;
    fingerprint: string;
  } | null;
}

export interface EngineConfig {
  port: number;
  token: string;
  generation: number;
  protocolVersion: number;
  serverInfo: {
    name: string;
    version: string;
  };
  capabilities: string[];
}

export interface ProjectFolderEntry {
  name: string;
  path: string;
  isDir: boolean;
}

export interface ProjectFolderListing {
  path: string;
  entries: ProjectFolderEntry[];
  truncated: boolean;
  error: string | null;
}

export interface ProjectFileContent {
  path: string;
  name: string;
  content: string | null;
  binary: boolean;
  size: number;
  error: string | null;
}

export interface NativeFileFilter {
  name: string;
  extensions: string[];
}

export interface PickFileOptions {
  title?: string;
  filters?: NativeFileFilter[];
  maxBytes?: number;
}

export interface NativeFileSelection {
  path: string;
  name: string;
  sizeBytes: number;
  modifiedAtUnix: number;
}

export interface SaveExternalImageResult {
  status: "saved" | "cancelled";
  fileName: string | null;
  byteCount: number | null;
}

export interface DiagnosticBundlePayload {
  engineSnapshot: unknown;
  webviewSnapshot: unknown;
}

export interface DiagnosticBundleResult {
  path: string;
  sizeBytes: number;
  createdAtUnix: number;
}

export interface LaunchRecoveryStatus {
  previousUncleanExit: boolean;
}

export interface UpdateConfiguration {
  configured: boolean;
  channel: "stable";
  currentVersion: string;
  platformPolicy: "code-signed" | "system-package-manager" | "development";
}

export interface UpdateCheckResult {
  available: boolean;
  currentVersion: string;
  version: string | null;
  body: string | null;
  publishedAtUnix: number | null;
}

export interface DbfoxDesktopBridge {
  readonly runtime: "electron";
  readonly browser?: DesktopBrowserBridge;
  readonly preview?: {
    create(content: string): Promise<{ id: string; url: string }>;
    release(id: string): Promise<void>;
  };
  readonly engine: {
    getConfig(): Promise<EngineConfig>;
    getStatus(): Promise<EngineStartupStatus>;
    restart(): Promise<void>;
    subscribe(listener: (status: EngineStartupStatus) => void): () => void;
  };
  readonly window: {
    isMaximized(): Promise<boolean>;
    minimize(): Promise<void>;
    toggleMaximize(): Promise<boolean>;
    close(): Promise<void>;
    subscribe(listener: (maximized: boolean) => void): () => void;
  };
  readonly files: {
    pickProjectFolder(): Promise<string | null>;
    pickFile(options?: PickFileOptions): Promise<NativeFileSelection | null>;
    readPickedFile(path: string): Promise<Uint8Array>;
    listProjectFolder(path: string): Promise<ProjectFolderListing>;
    readProjectFile(path: string): Promise<ProjectFileContent>;
    pickDlcPackage(): Promise<string | null>;
    saveExternalImage(url: string): Promise<SaveExternalImageResult>;
  };
  readonly shell: {
    openExternalHttps(url: string): Promise<void>;
    openDiagnosticLogs(): Promise<void>;
  };
  readonly diagnostics: {
    exportBundle(payload: DiagnosticBundlePayload): Promise<DiagnosticBundleResult>;
  };
  readonly lifecycle: {
    getRecoveryStatus(): Promise<LaunchRecoveryStatus>;
  };
  readonly updates: {
    getConfiguration(): Promise<UpdateConfiguration>;
    check(): Promise<UpdateCheckResult>;
    installPending(): Promise<void>;
  };
}

/** Main owns live pages. These values are display projections, never Agent authority. */
export interface BrowserPageState {
  id: string;
  url: string;
  title: string;
  loading: boolean;
  canGoBack: boolean;
  canGoForward: boolean;
  error: string | null;
  errors: string[];
  feedback: string | null;
}

export interface BrowserOpenRequest { id: string; url: string; kind: "page" | "document" }
export interface BrowserBounds { x: number; y: number; width: number; height: number }
export type BrowserCommand = "navigate" | "back" | "forward" | "reload" | "stop" | "focus";
export interface DesktopBrowserBridge {
  open(request: BrowserOpenRequest): Promise<BrowserPageState>;
  place(id: string, bounds: BrowserBounds | null): Promise<void>;
  command(id: string, command: BrowserCommand, url?: string): Promise<BrowserPageState>;
  close(id: string): Promise<void>;
  retainTabs(ids: string[]): Promise<void>;
  subscribe(listener: (state: BrowserPageState) => void): () => void;
  onNewTab(listener: (request: { parentId: string; url: string }) => void): () => void;
  onShortcut(listener: (request: { id: string; action: "address" | "close" }) => void): () => void;
}
