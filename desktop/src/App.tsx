import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import "./App.css";
import { setDialogContainer } from "./components/ui/dialogContainer";
import { setToastRoot, useToast } from "./components/toastState";
import { installClientErrorLogging, recordClientLog } from "./lib/diagnostics/clientLog";
import {
  selectActiveConversationId,
  selectActiveDockOpen,
  selectActiveWorkbench,
  useWorkspaceStore,
} from "./stores/workspaceStore";
import { openArtifactsDock } from "./stores/artifactDockStore";
import { useConversationStore } from "./stores/conversationStore";
import { DesktopLifecycleMonitor } from "./features/appShell/DesktopLifecycleMonitor";
import { Button, LoadingState, Tooltip, TooltipContent, TooltipTrigger } from "./components/ui";
import { SidebarSimpleIcon } from "./components/icons";
import { ConversationCenter } from "./features/appShell/ConversationCenter";
import { ConversationWorkspaceLayout } from "./features/appShell/ConversationWorkspaceLayout";
import { ResizableWorkspaceLayout } from "./features/appShell/ResizableWorkspaceLayout";
import { ProjectResourceSidebar } from "./features/resources/ProjectResourceSidebar";
import { productResourceConnectors } from "./features/resources/resourceConnectorComposition";
import { useProductDockBootstrap } from "./features/dock/useProductDockBootstrap";
import { useDlcStore } from "./features/dlc/extensionStore";
import {
  fetchAndLoadActiveExtensions,
  invalidateActiveFrontendExtensions,
} from "./features/dlc/extensionLoader";
import { getRuntimeSession, getUserErrorMessage, subscribeEngineState } from "./lib/api/client";
import TitleBar from "./components/TitleBar";
import { ConversationTitleActions } from "./features/conversation/workspace/ConversationTitleActions";
import { ThreadBeacon } from "./features/conversation/ThreadBeacon";
import { threadRunStatus } from "./features/conversation/runPresentation";
import { conversationTitle as shortConversationTitle } from "./features/conversation/conversationTitle";
import { useTheme } from "./hooks/themeContext";

const AppCommandPalette = lazy(() =>
  import("./features/appShell/AppCommandPalette").then((module) => ({
    default: module.AppCommandPalette,
  })),
);
const SettingsPage = lazy(() =>
  import("./features/settings/SettingsPage").then((module) => ({
    default: module.SettingsPage,
  })),
);
const ProjectCreateDialog = lazy(() =>
  import("./features/projects/ProjectCreateDialog").then((module) => ({
    default: module.ProjectCreateDialog,
  })),
);
const WorkspaceDock = lazy(() =>
  import("./features/appShell/WorkspaceDock").then((module) => ({
    default: module.WorkspaceDock,
  })),
);
const SettingsSidebar = lazy(() =>
  import("./features/settings/SettingsSidebar").then((module) => ({
    default: module.SettingsSidebar,
  })),
);
function WorkspaceDockFallback({ open }: { open: boolean }) {
  return (
    <div className="app-dock-fallback" data-collapsed={!open || undefined} role="status" aria-label="正在载入工作区">
      {open && <LoadingState label="正在载入工作区" />}
    </div>
  );
}

function SidebarFallback() {
  return (
    <div className="app-sidebar-fallback" role="status" aria-label="正在载入主导航">
      <span className="app-skeleton app-skeleton--heading" />
      <span className="app-skeleton app-skeleton--control" />
      <span className="app-skeleton app-skeleton--control" />
      <span className="app-skeleton app-skeleton--row" />
      <span className="app-skeleton app-skeleton--row" />
      <span className="app-skeleton app-skeleton--row-short" />
    </div>
  );
}

function AppLayoutFallback() {
  return (
    <div className="app-layout-fallback">
      <SidebarFallback />
      <div className="app-layout-fallback__workspace">
        <TitleBar />
        <div className="app-layout-fallback__loading"><LoadingState label="正在载入工作区" /></div>
      </div>
    </div>
  );
}


export default function App() {
  const { appearance } = useTheme();
  const [preferredDockWidth, setPreferredDockWidth] = useState<number | undefined>();
  const [showCommandPalette, setShowCommandPalette] = useState(false);
  const loadedEngineGenerationRef = useRef(0);

  const { toast } = useToast();

  // ── Store initialization (mount once) ──
  useEffect(() => {
    installClientErrorLogging();
    const refreshConversationIndex = () => {
      void useConversationStore.getState().initConversations().catch((error) => {
        recordClientLog("error", "读取对话列表失败", error);
      });
    };
    refreshConversationIndex();
    window.addEventListener("focus", refreshConversationIndex);
    void fetchAndLoadActiveExtensions().catch((error) => {
      recordClientLog("warning", "加载 DLC 扩展失败", error);
    });

    loadedEngineGenerationRef.current = getRuntimeSession().generation;
    let disposed = false;
    let unsubscribe: (() => void) | undefined;
    void subscribeEngineState((status) => {
      if (disposed) return;
      if (status.state !== "ready") {
        invalidateActiveFrontendExtensions();
        return;
      }
      const generation = status.generation ?? 0;
      if (generation <= loadedEngineGenerationRef.current) return;
      loadedEngineGenerationRef.current = generation;
      refreshConversationIndex();
      void fetchAndLoadActiveExtensions().catch((error) => {
        recordClientLog("warning", "重新加载 DLC 扩展失败", error);
      });
    }).then((cleanup) => {
      if (disposed) cleanup();
      else unsubscribe = cleanup;
    });

    return () => {
      disposed = true;
      window.removeEventListener("focus", refreshConversationIndex);
      unsubscribe?.();
    };
  }, []);

  // ── Store selectors ──
  const activeConversationId = useWorkspaceStore(selectActiveConversationId);
  const conversationTitle = useConversationStore((state) => {
    if (!activeConversationId) return undefined;
    return (state.detailById[activeConversationId]?.title
      ?? state.summaries.find((conversation) => conversation.id === activeConversationId)?.title
      ?? "").trim() || "新对话";
  });
  const dockOpen = useWorkspaceStore(selectActiveDockOpen);
  const conversationStatus = useConversationStore(state => activeConversationId
    ? threadRunStatus(state.detailById[activeConversationId], state.summaries.find(summary => summary.id === activeConversationId))
    : null);
  const setDockOpen = useWorkspaceStore((s) => s.setDockOpen);
  const dockWidth = useWorkspaceStore(state => selectActiveWorkbench(state).dockWidth);
  const setDockWidth = useWorkspaceStore(state => state.setDockWidth);
  const showSmartQueryHome = useWorkspaceStore((s) => s.showSmartQueryHome);
  const openConversationCenter = useWorkspaceStore((s) => s.openConversationCenter);
  const settingsOpen = useWorkspaceStore((s) => s.settingsOpen);
  const settingsSection = useWorkspaceStore((s) => s.settingsSection);
  const openSettings = useWorkspaceStore((s) => s.openSettings);
  const closeSettings = useWorkspaceStore((s) => s.closeSettings);
  const setSettingsSection = useWorkspaceStore((s) => s.setSettingsSection);

  // Product-level Dock bootstrap (Console for active datasource, Artifacts for active conversation)
  useProductDockBootstrap(activeConversationId);

  const paletteRequest = useRef(0);
  const openConversationFromPalette = useCallback(
    async (conversationId: string, projectId: string) => {
      const request = ++paletteRequest.current;
      const origin = useWorkspaceStore.getState();
      try {
        const detail = await useConversationStore.getState().openConversation(conversationId);
        const current = useWorkspaceStore.getState();
        if (request !== paletteRequest.current || current.activeProjectId !== origin.activeProjectId
          || current.mainSurfaceByProject !== origin.mainSurfaceByProject || current.settingsOpen !== origin.settingsOpen) return;
        if (detail.project_id !== projectId) {
          toast("对话所属项目已变化，请重新搜索。", "warning");
          return;
        }
        current.setActiveProject(projectId);
        openConversationCenter(conversationId);
      } catch (error) {
        if (request === paletteRequest.current) toast(getUserErrorMessage(error, "无法打开对话，请重试。"), "error");
      }
    },
    [openConversationCenter, toast],
  );

  // Resource connector composition
  const dlcConnectors = useDlcStore((s) => s.contributions.connectors);
  const connectors = productResourceConnectors(toast, dlcConnectors);

  // Layout UI states
  const sidebarCollapsed = useWorkspaceStore(state => state.sidebarCollapsed);
  const setSidebarCollapsed = useWorkspaceStore(state => state.setSidebarCollapsed);
  const toggleSidebarCollapse = useCallback(() => setSidebarCollapsed(!useWorkspaceStore.getState().sidebarCollapsed), [setSidebarCollapsed]);
  const handleOpenSettings = useCallback(() => {
    openSettings("appearance");
  }, [openSettings]);

  // Global search, focus and Dock shortcuts.
  useEffect(() => {
    const handleGlobalKeyDown = (event: KeyboardEvent) => {
      const mod = event.ctrlKey || event.metaKey;
      if (!mod) return;

      if (event.key.toLowerCase() === "k") {
        event.preventDefault();
        setShowCommandPalette((value) => !value);
      }
      if (event.key === "1") {
        event.preventDefault();
        if (activeConversationId) openConversationCenter(activeConversationId);
        else showSmartQueryHome();
      }
      if (event.key === "4" && activeConversationId) {
        event.preventDefault();
        openArtifactsDock(activeConversationId);
      }
      if (event.key === "\\") {
        event.preventDefault();
        setDockOpen(!dockOpen);
      }
    };
    window.addEventListener("keydown", handleGlobalKeyDown);
    return () => window.removeEventListener("keydown", handleGlobalKeyDown);
  }, [
    activeConversationId,
    dockOpen,
    openConversationCenter,
    setDockOpen,
    showSmartQueryHome,
  ]);

  return (
    <div className="app-shell">
      <div
        className="app-shell-inner"
        ref={useCallback((el: HTMLDivElement | null) => { setDialogContainer(el); setToastRoot(el); }, [])}
      >
        <DesktopLifecycleMonitor showToast={toast} />
        {/* Window body: left tree | center conversation | right dock */}
        <main className="app-body">
          <Suspense fallback={<AppLayoutFallback />}>
            <ResizableWorkspaceLayout
              key={settingsOpen ? "settings" : "workspace"}
              sidebarCollapsed={sidebarCollapsed && !settingsOpen}
              settingsOpen={settingsOpen}
              sidebar={settingsOpen ? (
                <Suspense fallback={<SidebarFallback />}>
                  <SettingsSidebar
                    section={settingsSection}
                    onSectionChange={setSettingsSection}
                    onClose={closeSettings}
                  />
                </Suspense>
              ) : (
                <ProjectResourceSidebar
                  connectors={connectors}
                  collapsed={sidebarCollapsed && !settingsOpen}
                  onToggleCollapse={toggleSidebarCollapse}
                  onNewProject={() => useWorkspaceStore.getState().openProjectCreate()}
                  onOpenSettings={handleOpenSettings}
                  onSearch={() => setShowCommandPalette(true)}
                />
              )}
              workspace={
                <div className="app-workspace">
                  <TitleBar title={settingsOpen || !conversationTitle ? undefined : shortConversationTitle(conversationTitle)} titleHint={conversationTitle}
                    workspaceAction={!settingsOpen && !dockOpen && (
                      <Tooltip>
                        <TooltipTrigger asChild>
                          <Button type="button" size="icon-sm" variant="ghost" aria-label="展开工作区" onClick={() => setDockOpen(true)}>
                            <SidebarSimpleIcon size={20} mirrored aria-hidden="true" />
                          </Button>
                        </TooltipTrigger>
                        <TooltipContent>展开工作区</TooltipContent>
                      </Tooltip>
                    )}
                    leading={activeConversationId ? <ThreadBeacon status={conversationStatus} /> : undefined}
                    actions={!settingsOpen && activeConversationId && conversationTitle
                      ? <ConversationTitleActions conversationId={activeConversationId} title={conversationTitle} /> : undefined} />
                  <div className="app-workspace__body">
                    {settingsOpen ? (
                      <section className="app-main app-main--settings">
                        <Suspense fallback={<LoadingState label="正在载入设置" />}>
                          <div className="app-main-scroll">
                            <SettingsPage section={settingsSection} showToast={toast} />
                          </div>
                        </Suspense>
                      </section>
                    ) : (
                      <ConversationWorkspaceLayout
                        dockOpen={dockOpen}
                        preferredWidth={preferredDockWidth}
                        defaultWidthPercent={appearance.artifactDockWidth}
                        savedWidth={dockWidth}
                        onWidthChange={setDockWidth}
                        conversation={(
                          <section className="app-main app-main--conversation">
                            <div className="app-main-scroll">
                              <ConversationCenter
                                onNewProject={() => useWorkspaceStore.getState().openProjectCreate()}
                              />
                            </div>
                          </section>
                        )}
                        dock={(
                          <Suspense fallback={<WorkspaceDockFallback open={dockOpen} />}>
                            <WorkspaceDock
                              activeConversationId={activeConversationId}
                              showToast={toast}
                              onPreferredWidthChange={setPreferredDockWidth}
                            />
                          </Suspense>
                        )}
                      />
                    )}
                  </div>
                </div>
              }
            />
          </Suspense>

          <Suspense fallback={null}>
            <ProjectCreateDialog />
          </Suspense>

          {showCommandPalette && (
            <Suspense fallback={null}>
              <AppCommandPalette
                showSmartQueryHome={showSmartQueryHome}
                showProjectOverview={projectId => {
                  const store = useWorkspaceStore.getState();
                  if (projectId) store.setActiveProject(projectId);
                  store.showProjectOverview();
                }}
                openConversation={openConversationFromPalette}
                openSettings={openSettings}
                onClose={() => setShowCommandPalette(false)}
              />
            </Suspense>
          )}

        </main>
      </div>
    </div>
  );
}
