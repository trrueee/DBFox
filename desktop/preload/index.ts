import { contextBridge, ipcRenderer } from "electron";

import {
  DESKTOP_CHANNELS,
  type DbfoxDesktopBridge,
  type EngineConfig,
  type EngineStartupStatus,
  type DiagnosticBundlePayload,
  type PickFileOptions,
  type NativeFileSelection,
  type BrowserOpenRequest,
  type BrowserBounds,
  type BrowserCommand,
  type BrowserPageState,
} from "../shared/desktopContract";

const bridge: DbfoxDesktopBridge = Object.freeze({
  runtime: "electron",
  browser: Object.freeze({
    onShortcut: (listener: (request: { id: string; action: "address" | "close" }) => void) => {
      const handler = (_event: Electron.IpcRendererEvent, request: { id: string; action: "address" | "close" }) => listener(request);
      ipcRenderer.on(DESKTOP_CHANNELS.browserShortcut, handler);
      return () => ipcRenderer.removeListener(DESKTOP_CHANNELS.browserShortcut, handler);
    },
    open: (request: BrowserOpenRequest) => ipcRenderer.invoke(DESKTOP_CHANNELS.browserOpen, request),
    place: (id: string, bounds: BrowserBounds | null) => ipcRenderer.invoke(DESKTOP_CHANNELS.browserPlace, id, bounds),
    command: (id: string, command: BrowserCommand, url?: string) => ipcRenderer.invoke(DESKTOP_CHANNELS.browserCommand, id, command, url),
    close: (id: string) => ipcRenderer.invoke(DESKTOP_CHANNELS.browserClose, id),
    retainTabs: (ids: string[]) => ipcRenderer.invoke(DESKTOP_CHANNELS.browserRetainTabs, ids),
    subscribe(listener: (state: BrowserPageState) => void) {
      const handler = (_event: Electron.IpcRendererEvent, state: BrowserPageState) => listener(state);
      ipcRenderer.on(DESKTOP_CHANNELS.browserState, handler);
      return () => ipcRenderer.removeListener(DESKTOP_CHANNELS.browserState, handler);
    },
    onNewTab(listener: (request: { parentId: string; url: string }) => void) {
      const handler = (_event: Electron.IpcRendererEvent, request: { parentId: string; url: string }) => listener(request);
      ipcRenderer.on(DESKTOP_CHANNELS.browserNewTab, handler);
      return () => ipcRenderer.removeListener(DESKTOP_CHANNELS.browserNewTab, handler);
    },
  }),
  preview: Object.freeze({
    create: (content: string) => ipcRenderer.invoke(DESKTOP_CHANNELS.htmlPreviewCreate, content) as Promise<{ id: string; url: string }>,
    release: (id: string) => ipcRenderer.invoke(DESKTOP_CHANNELS.htmlPreviewRelease, id) as Promise<void>,
  }),
  engine: Object.freeze({
    getConfig: () => ipcRenderer.invoke(DESKTOP_CHANNELS.getEngineConfig) as Promise<EngineConfig>,
    getStatus: () => ipcRenderer.invoke(DESKTOP_CHANNELS.getEngineStatus) as Promise<EngineStartupStatus>,
    restart: () => ipcRenderer.invoke(DESKTOP_CHANNELS.restartEngine) as Promise<void>,
    subscribe(listener: (status: EngineStartupStatus) => void): () => void {
      const handler = (_event: Electron.IpcRendererEvent, status: EngineStartupStatus) => listener(status);
      ipcRenderer.on(DESKTOP_CHANNELS.engineState, handler);
      return () => ipcRenderer.removeListener(DESKTOP_CHANNELS.engineState, handler);
    },
  }),
  window: Object.freeze({
    isMaximized: () => ipcRenderer.invoke(DESKTOP_CHANNELS.windowIsMaximized) as Promise<boolean>,
    minimize: () => ipcRenderer.invoke(DESKTOP_CHANNELS.windowMinimize) as Promise<void>,
    toggleMaximize: () => ipcRenderer.invoke(DESKTOP_CHANNELS.windowToggleMaximize) as Promise<boolean>,
    close: () => ipcRenderer.invoke(DESKTOP_CHANNELS.windowClose) as Promise<void>,
    subscribe(listener: (maximized: boolean) => void): () => void {
      const handler = (_event: Electron.IpcRendererEvent, maximized: boolean) => listener(maximized);
      ipcRenderer.on(DESKTOP_CHANNELS.windowState, handler);
      return () => ipcRenderer.removeListener(DESKTOP_CHANNELS.windowState, handler);
    },
  }),
  files: Object.freeze({
    pickProjectFolder: () => ipcRenderer.invoke(DESKTOP_CHANNELS.pickProjectFolder) as Promise<string | null>,
    pickFile: (options?: PickFileOptions) => ipcRenderer.invoke(
      DESKTOP_CHANNELS.pickFile,
      options,
    ) as Promise<NativeFileSelection | null>,
    readPickedFile: (path: string) => ipcRenderer.invoke(
      DESKTOP_CHANNELS.readPickedFile,
      path,
    ) as Promise<Uint8Array>,
    listProjectFolder: (path: string) => ipcRenderer.invoke(DESKTOP_CHANNELS.listProjectFolder, path),
    readProjectFile: (path: string) => ipcRenderer.invoke(DESKTOP_CHANNELS.readProjectFile, path),
    pickDlcPackage: () => ipcRenderer.invoke(DESKTOP_CHANNELS.pickDlcPackage) as Promise<string | null>,
    saveExternalImage: (url: string) => ipcRenderer.invoke(DESKTOP_CHANNELS.saveExternalImage, url),
  }),
  shell: Object.freeze({
    openExternalHttps: (url: string) => ipcRenderer.invoke(DESKTOP_CHANNELS.openExternalHttps, url) as Promise<void>,
    openDiagnosticLogs: () => ipcRenderer.invoke(DESKTOP_CHANNELS.openDiagnosticLogs) as Promise<void>,
  }),
  diagnostics: Object.freeze({
    exportBundle: (payload: DiagnosticBundlePayload) => ipcRenderer.invoke(DESKTOP_CHANNELS.exportDiagnosticBundle, payload),
  }),
  lifecycle: Object.freeze({
    getRecoveryStatus: () => ipcRenderer.invoke(DESKTOP_CHANNELS.getLaunchRecoveryStatus),
  }),
  updates: Object.freeze({
    getConfiguration: () => ipcRenderer.invoke(DESKTOP_CHANNELS.getUpdateConfiguration),
    check: () => ipcRenderer.invoke(DESKTOP_CHANNELS.checkForUpdate),
    installPending: () => ipcRenderer.invoke(DESKTOP_CHANNELS.installPendingUpdate),
  }),
});

contextBridge.exposeInMainWorld("dbfoxDesktop", bridge);
