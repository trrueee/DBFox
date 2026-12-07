import { create } from "zustand";
import { persist } from "zustand/middleware";
import { restoreWorkspaceSnapshot, workspaceSnapshot, workspaceStorage, WORKSPACE_STORAGE_KEY } from "./workspacePersistence";
import type { WorkbenchReference } from "../types/workspace";
import type {
  MainSurfaceRef,
  WorkspaceCenterMode,
  WorkspaceDockTab,
} from "../types/workspace";
import type { AppSettingsSection } from "../types/settings";
import type {
  DockStateProjection,
  DockSurfaceProjection,
} from "../lib/api/generated/types.gen";

export interface ConversationWorkbenchState {
  scopeId: string;
  open: boolean;
  activeViewKey: string | null;
  tabs: WorkspaceDockTab[];
  references: WorkbenchReference[];
  draftConversationId?: string;
  dockWidth?: number;
  draftInput?: string;
  durableDock?: { cursor: number; keys: ReadonlySet<string> };
}

interface WorkspaceState {
  activeProjectId: string;
  mainSurfaceByProject: Record<string, MainSurfaceRef>;
  workbenchByConversation: Record<string, ConversationWorkbenchState>;
  centerMode: WorkspaceCenterMode;
  centerReturnMode: WorkspaceCenterMode;
  pendingAsk: string | null;
  settingsOpen: boolean;
  settingsSection: AppSettingsSection;
  projectCreateOpen: boolean;
  sidebarCollapsed: boolean;
}

interface WorkspaceActions {
  setActiveProject: (projectId: string) => void;
  setProjectActiveConversation: (projectId: string, conversationId: string) => void;
  promoteDraftWorkbenchToConversation: (projectId: string, conversationId: string) => void;
  setProjectMainSurface: (projectId: string, surface: MainSurfaceRef) => void;
  openSettings: (section?: AppSettingsSection) => void;
  closeSettings: () => void;
  setSettingsSection: (section: AppSettingsSection) => void;
  setDockOpen: (open: boolean) => void;
  setDockWidth: (width: number) => void;
  setDraftInput: (value: string, workbenchKey?: string) => void;
  setSidebarCollapsed: (collapsed: boolean) => void;
  setDockActiveTab: (viewKey: string) => void;
  closeDockTab: (viewKey: string) => void;
  reconcileDockViewTypes: (allowedViewTypes: readonly string[]) => void;
  showSmartQueryHome: (initialAsk?: string) => void;
  showProjectOverview: () => void;
  openConversationCenter: (conversationId?: string) => void;
  openProjectCreate: () => void;
  closeProjectCreate: () => void;
  setProjectCreateOpen: (open: boolean) => void;
  clearPendingAsk: () => void;
  openDockTab: (tab: WorkspaceDockTab, activate?: boolean) => void;
  syncSessionDock: (conversationId: string, dock: DockStateProjection, projectId?: string | null) => void;
  updateDockTab: (
    viewKey: string,
    patch: Partial<Omit<WorkspaceDockTab, "viewKey" | "viewType">>,
  ) => void;
  addWorkbenchReference: (reference: WorkbenchReference) => void;
  removeWorkbenchReference: (reference: WorkbenchReference) => void;
  clearWorkbenchReferences: (workbenchKey?: string) => void;
  ensureActiveWorkbenchScope: () => string;
  setDraftConversationId: (conversationId: string, workbenchKey?: string) => void;
}

export type WorkspaceStore = WorkspaceState & WorkspaceActions;

let workbenchScopeSequence = 0;

function createWorkbenchScopeId(): string {
  const randomUuid = globalThis.crypto?.randomUUID;
  if (typeof randomUuid === "function") return randomUuid.call(globalThis.crypto);
  workbenchScopeSequence += 1;
  return `workbench-${workbenchScopeSequence}`;
}

function createWorkbench(): ConversationWorkbenchState {
  return {
    scopeId: createWorkbenchScopeId(),
    open: false,
    activeViewKey: null,
    tabs: [],
    references: [],
  };
}

const EMPTY_WORKBENCH: ConversationWorkbenchState = Object.freeze({
  scopeId: "workbench-empty",
  open: false,
  activeViewKey: null,
  tabs: Object.freeze([]) as unknown as WorkspaceDockTab[],
  references: Object.freeze([]) as unknown as WorkbenchReference[],
});

export function getActiveWorkbenchKey(
  state: Pick<WorkspaceState, "activeProjectId" | "mainSurfaceByProject">,
  conversationIdOverride?: string,
): string {
  if (conversationIdOverride) return conversationIdOverride;
  const projectId = state.activeProjectId;
  if (!projectId) return "draft:default";
  const surface = state.mainSurfaceByProject[projectId];
  if (surface?.kind === "new-conversation") return `draft:${projectId}`;
  if (surface?.kind === "conversation" && surface.conversationId) {
    return surface.conversationId;
  }
  return `draft:${projectId}`;
}

/** The shell surface is the sole authority for the selected Conversation. */
export function selectActiveConversationId(
  state: Pick<WorkspaceState, "activeProjectId" | "mainSurfaceByProject">,
): string | null {
  const surface = state.activeProjectId
    ? state.mainSurfaceByProject[state.activeProjectId]
    : undefined;
  return surface?.kind === "conversation" && surface.conversationId
    ? surface.conversationId
    : null;
}

export function selectActiveWorkbench(state: WorkspaceStore): ConversationWorkbenchState {
  return state.workbenchByConversation[getActiveWorkbenchKey(state)] ?? EMPTY_WORKBENCH;
}

export const selectActiveDockOpen = (state: WorkspaceStore): boolean =>
  selectActiveWorkbench(state).open;
export const selectActiveDockViewKey = (state: WorkspaceStore): string | null =>
  selectActiveWorkbench(state).activeViewKey;
export const selectActiveDockTabs = (state: WorkspaceStore): WorkspaceDockTab[] =>
  selectActiveWorkbench(state).tabs;
export const selectActiveWorkbenchScopeId = (state: WorkspaceStore): string =>
  selectActiveWorkbench(state).scopeId;
export const selectActiveWorkbenchReferences = (
  state: WorkspaceStore,
): WorkbenchReference[] => selectActiveWorkbench(state).references;

function updateActiveWorkbench(
  state: WorkspaceState,
  update: (workbench: ConversationWorkbenchState) => ConversationWorkbenchState,
  key = getActiveWorkbenchKey(state),
): Pick<WorkspaceState, "workbenchByConversation"> {
  const current = state.workbenchByConversation[key] ?? createWorkbench();
  return {
    workbenchByConversation: {
      ...state.workbenchByConversation,
      [key]: update(current),
    },
  };
}

export const useWorkspaceStore = create<WorkspaceStore>()(persist((set, get) => ({
  activeProjectId: "",
  mainSurfaceByProject: {},
  workbenchByConversation: {},
  centerMode: "home",
  centerReturnMode: "home",
  pendingAsk: null,
  settingsOpen: false,
  settingsSection: "appearance",
  projectCreateOpen: false,
  sidebarCollapsed: false,
  setSidebarCollapsed: (sidebarCollapsed) => set({ sidebarCollapsed }),

  setActiveProject: (activeProjectId) => set({ activeProjectId }),

  setProjectActiveConversation: (projectId, conversationId) =>
    set((state) => ({
      mainSurfaceByProject: {
        ...state.mainSurfaceByProject,
        [projectId]: { kind: "conversation", conversationId },
      },
    })),

  promoteDraftWorkbenchToConversation: (projectId, conversationId) =>
    set((state) => {
      const draftKey = `draft:${projectId}`;
      const nextWorkbenches = { ...state.workbenchByConversation };
      if (!nextWorkbenches[conversationId] && nextWorkbenches[draftKey]) {
        // The stable scope ID lets capability-owned state follow the draft
        // into the durable Conversation without copying domain state.
        nextWorkbenches[conversationId] = nextWorkbenches[draftKey];
        delete nextWorkbenches[draftKey];
      }
      return {
        workbenchByConversation: nextWorkbenches,
      };
    }),

  setProjectMainSurface: (projectId, surface) =>
    set((state) => ({
      mainSurfaceByProject: { ...state.mainSurfaceByProject, [projectId]: surface },
    })),

  openSettings: (settingsSection = "appearance") =>
    set({ settingsOpen: true, settingsSection }),
  closeSettings: () => set({ settingsOpen: false }),
  setSettingsSection: (settingsSection) => set({ settingsSection }),

  setDockOpen: (open) =>
    set((state) => updateActiveWorkbench(state, (workbench) => ({ ...workbench, open }))),
  setDockWidth: (dockWidth) => {
    if (!Number.isFinite(dockWidth)) return;
    set((state) => updateActiveWorkbench(state, (workbench) => ({ ...workbench, dockWidth: Math.min(2400, Math.max(320, Math.round(dockWidth))) })));
  },
  setDraftInput: (draftInput, workbenchKey) =>
    set((state) => updateActiveWorkbench(state, (workbench) => ({ ...workbench, draftInput }), workbenchKey)),

  setDockActiveTab: (activeViewKey) =>
    set((state) => ({
      ...updateActiveWorkbench(state, (workbench) => ({
        ...workbench,
        open: true,
        activeViewKey,
      })),
      settingsOpen: false,
    })),

  closeDockTab: (viewKey) =>
    set((state) => updateActiveWorkbench(state, (workbench) => {
      const tabs = workbench.tabs.filter((tab) => tab.viewKey !== viewKey);
      const activeIndex = workbench.tabs.findIndex(
        (tab) => tab.viewKey === workbench.activeViewKey,
      );
      const activeViewKey = workbench.activeViewKey === viewKey
        ? (tabs[Math.min(Math.max(activeIndex, 0), tabs.length - 1)]?.viewKey ?? null)
        : workbench.activeViewKey;
      return { ...workbench, tabs, activeViewKey };
    })),

  reconcileDockViewTypes: (allowedViewTypes) =>
    set((state) => {
      const allowed = new Set(allowedViewTypes);
      const workbenchByConversation = Object.fromEntries(
        Object.entries(state.workbenchByConversation).map(([key, workbench]) => {
          const tabs = workbench.tabs.filter((tab) => allowed.has(tab.viewType));
          const activeViewKey = tabs.some((tab) => tab.viewKey === workbench.activeViewKey)
            ? workbench.activeViewKey
            : (tabs[0]?.viewKey ?? null);
          return [key, {
            ...workbench,
            tabs,
            activeViewKey,
            open: tabs.length ? workbench.open : false,
          }];
        }),
      );
      return { workbenchByConversation };
    }),

  openDockTab: (tab, activate = true) =>
    set((state) => ({
      ...updateActiveWorkbench(state, (workbench) => {
        const existing = workbench.tabs.find((item) => item.viewKey === tab.viewKey);
        if (existing && existing.viewType !== tab.viewType) {
          throw new Error(
            `Cannot open tab with viewKey "${tab.viewKey}" and viewType "${tab.viewType}": already registered with viewType "${existing.viewType}".`,
          );
        }
        const opened = existing && tab.preview ? { ...tab, preview: existing.preview } : tab;
        const tabs = existing
          ? workbench.tabs.map((item) => item.viewKey === tab.viewKey ? { ...item, ...opened } : item)
          : [...workbench.tabs.filter(item => !(tab.preview && item.preview && item.viewType === tab.viewType)), opened];
        return {
          ...workbench,
          tabs,
          open: activate ? true : workbench.open,
          activeViewKey: activate ? tab.viewKey : workbench.activeViewKey,
        };
      }),
      settingsOpen: false,
    })),

  syncSessionDock: (conversationId, dock, projectId) =>
    set((state) => updateActiveWorkbench(state, (workbench) => {
      const cursor = dock.cursor ?? 0;
      if (workbench.durableDock && cursor <= workbench.durableDock.cursor) return workbench;
      const mapped = (dock.surfaces ?? []).map((surface) => dockSurfaceToTab(surface, conversationId, projectId));
      const mappedKeys = new Set(mapped.map((tab) => tab.viewKey));
      const workspaceFiles = mapped.filter((tab) => tab.viewType === "dbfox.workspace.file");
      const localOnly = workbench.tabs.filter((tab) => {
        if (mappedKeys.has(tab.viewKey) || workbench.durableDock?.keys.has(tab.viewKey)) return false;
        if (tab.viewType !== "dbfox.workspace.file") return true;
        // A file opened in the draft may still have a local tab after promotion.
        const target = tab.target;
        return !workspaceFiles.some((file) => {
          const current = file.target;
          return (tab.preview && file.preview) || (target?.type === "object" && current?.type === "object"
            && target.object.id === current.object.id && target.object.version === current.object.version
            && target.authority?.id === current.authority?.id);
        });
      });
      const tabs = [...mapped, ...localOnly];
      const previousFocus = tabs.some((tab) => tab.viewKey === workbench.activeViewKey) ? workbench.activeViewKey : null;
      const activeViewKey = dock.active_surface_key && mappedKeys.has(dock.active_surface_key)
        ? dock.active_surface_key
        : previousFocus ?? tabs.at(-1)?.viewKey ?? null;
      return {
        ...workbench,
        tabs,
        activeViewKey,
        durableDock: { cursor, keys: mappedKeys },
        open: Boolean(dock.active_surface_key) || workbench.open,
      };
    }, conversationId)),

  updateDockTab: (viewKey, patch) =>
    set((state) => updateActiveWorkbench(state, (workbench) => {
      const safePatch = { ...patch };
      delete (safePatch as Record<string, unknown>).viewKey;
      delete (safePatch as Record<string, unknown>).viewType;
      return {
        ...workbench,
        tabs: workbench.tabs.map((tab) =>
          tab.viewKey === viewKey ? { ...tab, ...safePatch } : tab,
        ),
      };
    })),

  addWorkbenchReference: (reference) =>
    set((state) => updateActiveWorkbench(state, (workbench) => ({
      ...workbench,
      references: workbench.references.some(
        (item) => workbenchReferenceKey(item) === workbenchReferenceKey(reference),
      )
        ? workbench.references
        : [...workbench.references, reference].slice(-12),
    }))),

  removeWorkbenchReference: (reference) =>
    set((state) => updateActiveWorkbench(state, (workbench) => ({
      ...workbench,
      references: workbench.references.filter(
        (item) => workbenchReferenceKey(item) !== workbenchReferenceKey(reference),
      ),
    }))),

  clearWorkbenchReferences: (workbenchKey) =>
    set((state) => updateActiveWorkbench(state, (workbench) => ({
      ...workbench,
      references: [],
    }), workbenchKey)),

  setDraftConversationId: (draftConversationId, workbenchKey) =>
    set((state) => updateActiveWorkbench(state, (workbench) => ({ ...workbench, draftConversationId }), workbenchKey)),

  ensureActiveWorkbenchScope: () => {
    const state = get();
    const key = getActiveWorkbenchKey(state);
    const existing = state.workbenchByConversation[key];
    if (existing) return existing.scopeId;
    const created = createWorkbench();
    set({
      workbenchByConversation: {
        ...state.workbenchByConversation,
        [key]: created,
      },
    });
    return created.scopeId;
  },

  showSmartQueryHome: (initialAsk) =>
    set((state) => {
      const projectId = state.activeProjectId;
      return {
        centerMode: "home",
        centerReturnMode: "home",
        pendingAsk: initialAsk ?? null,
        settingsOpen: false,
        mainSurfaceByProject: projectId
          ? {
              ...state.mainSurfaceByProject,
              [projectId]: { kind: "new-conversation" },
            }
          : state.mainSurfaceByProject,
      };
    }),

  showProjectOverview: () =>
    set((state) => ({
      centerMode: "project",
      centerReturnMode: "project",
      pendingAsk: null,
      settingsOpen: false,
      mainSurfaceByProject: state.activeProjectId
        ? {
            ...state.mainSurfaceByProject,
            [state.activeProjectId]: { kind: "project-overview" },
          }
        : state.mainSurfaceByProject,
    })),

  openConversationCenter: (conversationId) =>
    set((state) => {
      const projectId = state.activeProjectId;
      const targetConversationId = conversationId
        ?? (projectId && state.mainSurfaceByProject[projectId]?.kind === "conversation"
          ? state.mainSurfaceByProject[projectId].conversationId
          : undefined);
      return {
        centerMode: "conversation",
        centerReturnMode: "conversation",
        settingsOpen: false,
        mainSurfaceByProject: projectId
          ? {
              ...state.mainSurfaceByProject,
              [projectId]: targetConversationId
                ? { kind: "conversation", conversationId: targetConversationId }
                : { kind: "new-conversation" },
            }
          : state.mainSurfaceByProject,
      };
    }),

  openProjectCreate: () => set({ projectCreateOpen: true, settingsOpen: false }),
  closeProjectCreate: () => set({ projectCreateOpen: false }),
  setProjectCreateOpen: (projectCreateOpen) =>
    set((state) => ({
      projectCreateOpen,
      settingsOpen: projectCreateOpen ? false : state.settingsOpen,
    })),
  clearPendingAsk: () => set({ pendingAsk: null }),
}), {
  name: WORKSPACE_STORAGE_KEY,
  version: 1,
  storage: workspaceStorage,
  partialize: workspaceSnapshot,
  merge: restoreWorkspaceSnapshot,
}));

function workbenchReferenceKey(reference: WorkbenchReference): string {
  if (reference.artifactId) return `artifact:${reference.artifactId}`;
  if (reference.object) {
    return `object:${reference.object.kind}:${reference.object.id}:${reference.object.version ?? ""}`;
  }
  if (reference.authority) {
    return `authority:${reference.authority.kind}:${reference.authority.id}:${reference.locator ?? ""}`;
  }
  return `locator:${reference.locator ?? reference.label}`;
}


const DOCK_KIND_TO_VIEW_TYPE: Record<DockSurfaceProjection["kind"], string> = {
  artifacts: "core.artifacts",
  artifact: "core.artifact",
  browser: "core.browser",
  computer: "core.computer",
  execution: "core.local-execution",
  resource: "dbfox.workspace.file",
};

function dockSurfaceToTab(
  surface: DockSurfaceProjection,
  conversationId: string,
  projectId?: string | null,
): WorkspaceDockTab {
  const viewType = DOCK_KIND_TO_VIEW_TYPE[surface.kind];
  const base: WorkspaceDockTab = {
    viewKey: surface.surface_key,
    viewType,
    title: surface.title,
    closeable: surface.kind !== "artifacts",
    preview: surface.is_preview ?? false,
    pinned: surface.is_pinned ?? false,
    sessionId: conversationId,
    ...(projectId ? { projectId } : {}),
    ...(surface.target_id && surface.kind === "execution" ? { stateKey: surface.target_id } : {}),
  };
  if (surface.kind === "artifacts") {
    return { ...base, target: { type: "conversation", id: conversationId } };
  }
  if (surface.kind === "resource" && surface.resource_target) {
    const { object, authority, locator } = surface.resource_target;
    return { ...base, target: { type: "object", object, authority, locator: locator ?? undefined } };
  }
  if (surface.kind === "artifact" && surface.target_id) {
    const selectedViewId = typeof surface.state?.selectedViewId === "string" ? surface.state.selectedViewId : undefined;
    return { ...base, ...(selectedViewId ? { selectedViewId } : {}), target: { type: "artifact", id: surface.target_id } };
  }
  if (surface.kind === "browser") {
    return { ...base, stateKey: surface.surface_key };
  }
  return base;
}
