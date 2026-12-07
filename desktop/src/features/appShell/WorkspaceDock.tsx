import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  QuestionIcon,
  ArrowsOutSimpleIcon,
  DotsThreeIcon,
  ArrowsInSimpleIcon,
  SidebarSimpleIcon,
  PushPinIcon,
  XIcon,
  ArrowLeftIcon,
  PlusIcon,
  GlobeSimpleIcon,
} from "@/components/icons";
import {
  Button,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
  EmptyState,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "../../components/ui";
import {
  selectActiveDockOpen,
  selectActiveDockTabs,
  selectActiveDockViewKey,
  selectActiveWorkbenchScopeId,
  selectActiveWorkbench,
  useWorkspaceStore,
} from "../../stores/workspaceStore";
import type { WorkspaceDockTab } from "../../types/workspace";
import type { DockViewRegistry } from "../dock/dockViewComposition";
import { activeDockTab, DEFAULT_REGISTRY, dockViewTitle, getDockView, visibleDockTabs } from "../dock/dockViewComposition";
import { useDlcStore } from "../dlc/extensionStore";
import type { DockViewContribution } from "../dock/types";
import type { WorkbenchReference } from "../../types/workspace";
import "./WorkspaceDock.css";
import { openBrowserTab } from "../browser/openBrowserTab";
import { mutateSessionDock, persistDockMutation } from "../../stores/artifactDockStore";
import { CORE_DOCK_VIEW_TYPES } from "../dlc/coreContributionIds";

export interface WorkspaceDockProps {
  activeConversationId: string | null;
  showToast: (message: string, type?: "success" | "error" | "warning" | "info") => void;
  registry?: DockViewRegistry;
  onPreferredWidthChange?: (width: number | undefined) => void;
}

const OVERFLOW_TRIGGER_RESERVE_PX = 30;

export interface DockTabWindow {
  start: number;
  end: number;
}

/**
 * Plans which tabs are directly visible in the tab strip. Tabs outside the
 * returned window are reachable through the overflow menu. The active tab is
 * always kept inside the window; when it would overflow, the window slides so
 * the active tab becomes its last entry.
 */
export function planDockTabWindow(
  widths: readonly number[],
  availableWidth: number,
  activeIndex: number,
  reservePx: number = OVERFLOW_TRIGGER_RESERVE_PX,
): DockTabWindow {
  const total = widths.length;
  if (total === 0 || availableWidth <= 0) return { start: 0, end: total };
  const limit = Math.max(0, availableWidth - reservePx);
  let used = 0;
  let end = 0;
  while (end < total && used + widths[end] <= limit) {
    used += widths[end];
    end += 1;
  }
  if (end >= total) return { start: 0, end: total };
  const anchor = Math.min(Math.max(activeIndex, 0), total - 1);
  if (anchor < end) return { start: 0, end: Math.max(end, 1) };
  end = anchor + 1;
  let start = end;
  used = 0;
  while (start > 0 && used + widths[start - 1] <= limit) {
    start -= 1;
    used += widths[start];
  }
  // The anchor itself is always visible, even if it alone exceeds the limit.
  if (start >= end) start = end - 1;
  return { start, end };
}

function dockTabIcon(
  tab: WorkspaceDockTab,
  registry: DockViewRegistry,
  dlcDockViews: readonly DockViewContribution[],
) {
  return getDockView(tab.viewType, registry, dlcDockViews)?.icon(tab)
    ?? <QuestionIcon size={16} aria-hidden="true" />;
}

export function WorkspaceDock({
  activeConversationId,
  showToast,
  registry = DEFAULT_REGISTRY,
  onPreferredWidthChange,
}: WorkspaceDockProps) {
  const dockOpen = useWorkspaceStore(selectActiveDockOpen);
  const dockTabs = useWorkspaceStore(selectActiveDockTabs);
  const activeViewKey = useWorkspaceStore(selectActiveDockViewKey);
  const workbenchScopeId = useWorkspaceStore(selectActiveWorkbenchScopeId);
  const addWorkbenchReference = useWorkspaceStore((s) => s.addWorkbenchReference);
  const setDockOpen = useWorkspaceStore((s) => s.setDockOpen);
  const setDockActiveTab = useWorkspaceStore((s) => s.setDockActiveTab);
  const closeDockTab = useWorkspaceStore((s) => s.closeDockTab);
  const updateDockTab = useWorkspaceStore((s) => s.updateDockTab);
  const activeProjectId = useWorkspaceStore((s) => s.activeProjectId);
  const restoreFocusAfterCloseRef = useRef(false);
  const handleResourceAction = useCallback((action: "focus" | "close" | "pin" | "unpin" | "update_state", viewKey: string) => {
    if (!activeConversationId || !viewKey.startsWith("resource:")) return false;
    void mutateSessionDock(activeConversationId, { action, surface_key: viewKey }, activeProjectId).catch(() => {
      if (action === "close") restoreFocusAfterCloseRef.current = false;
      showToast("无法更新文件页签，请重试。", "error");
    });
    return true;
  }, [activeConversationId, activeProjectId, showToast]);
  const handleCloseTab = useCallback((viewKey: string) => {
    restoreFocusAfterCloseRef.current = true;
    if (handleResourceAction("close", viewKey)) return;
    closeDockTab(viewKey);
    persistDockMutation(activeConversationId, { action: "close", surface_key: viewKey });
    void window.dbfoxDesktop?.browser?.close(viewKey).catch(() => undefined);
  }, [activeConversationId, closeDockTab, handleResourceAction]);
  const handleAsk = useCallback((reference: WorkbenchReference, message?: string) => {
    const current = useWorkspaceStore.getState();
    if (current.activeProjectId !== activeProjectId || selectActiveWorkbenchScopeId(current) !== workbenchScopeId) return;
    addWorkbenchReference(reference);
    if (typeof message === "string" && message.trim() && message.length <= 4000) {
      const draft = selectActiveWorkbench(current).draftInput ?? "";
      current.setDraftInput(`${draft}${draft ? "\n\n" : ""}${message}`);
    }
  }, [activeProjectId, workbenchScopeId, addWorkbenchReference]);
  // Subscribe so active runtime contributions are reflected in production Dock consumers.
  const dlcDockViews = useDlcStore((s) => s.contributions.dockViews);
  useEffect(() => {
    const browser = window.dbfoxDesktop?.browser;
    if (!browser) return;
    let previous: string | null = null;
    const sync = () => {
      const ids = Object.values(useWorkspaceStore.getState().workbenchByConversation)
        .flatMap(value => value.tabs).filter(tab => tab.viewType === CORE_DOCK_VIEW_TYPES.browser).map(tab => tab.viewKey);
      const key = ids.join("|");
      if (key !== previous) { previous = key; void browser.retainTabs(ids).catch(() => undefined); }
    };
    sync(); return useWorkspaceStore.subscribe(sync);
  }, []);

  const visibleTabs = useMemo(() => visibleDockTabs(dockTabs, {
    workbenchScopeId, activeProjectId, activeConversationId,
  }, registry, dlcDockViews), [activeConversationId, activeProjectId, dlcDockViews, dockTabs, registry, workbenchScopeId]);

  const activeTab = activeDockTab(visibleTabs, activeViewKey);
  useEffect(() => {
    const close = () => { if (dockOpen && activeTab?.closeable) handleCloseTab(activeTab.viewKey); };
    const unsubscribe = window.dbfoxDesktop?.browser?.onShortcut(request => { if (request.action === "close") close(); });
    const keydown = (event: KeyboardEvent) => {
      if (!(event.ctrlKey || event.metaKey) || event.altKey) return;
      if (event.key.toLowerCase() === "t") { event.preventDefault(); void openBrowserTab().catch(() => showToast("无法打开新的网页标签。", "error")); }
      else if (dockOpen && event.key.toLowerCase() === "w") { event.preventDefault(); close(); }
    };
    window.addEventListener("keydown", keydown);
    return () => { unsubscribe?.(); window.removeEventListener("keydown", keydown); };
  }, [activeTab, handleCloseTab, dockOpen, showToast]);
  const preferredWidth = activeTab ? getDockView(activeTab.viewType, registry, dlcDockViews)?.preferredWidth : undefined;
  useLayoutEffect(() => { onPreferredWidthChange?.(preferredWidth); }, [onPreferredWidthChange, preferredWidth]);

  // ── Tab strip windowing: direct tabs + overflow menu (no hidden scrollbar) ──
  const tabsRef = useRef<HTMLDivElement>(null);
  const tabWidthsRef = useRef(new Map<string, number>());
  const tabTriggerRefs = useRef(new Map<string, HTMLButtonElement>());
  const overflowTriggerRef = useRef<HTMLButtonElement>(null);
  const collapseButtonRef = useRef<HTMLButtonElement>(null);
  const [tabWindow, setTabWindow] = useState<DockTabWindow | null>(null);
  const activeTabIndex = Math.max(
    0,
    visibleTabs.findIndex((tab) => tab.viewKey === activeTab?.viewKey),
  );

  const recomputeTabWindow = useCallback(() => {
    const container = tabsRef.current;
    if (!container || container.clientWidth <= 0) {
      setTabWindow((prev) => (prev === null ? prev : null));
      return;
    }
    const widths = visibleTabs.map((tab) => tabWidthsRef.current.get(tab.viewKey) ?? 0);
    const next = planDockTabWindow(widths, container.clientWidth, activeTabIndex);
    setTabWindow((prev) => (prev && prev.start === next.start && prev.end === next.end ? prev : next));
  }, [activeTabIndex, visibleTabs]);

  useLayoutEffect(() => {
    recomputeTabWindow();
    const container = tabsRef.current;
    if (!container || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(recomputeTabWindow);
    observer.observe(container);
    return () => observer.disconnect();
  }, [recomputeTabWindow]);

  const registerTabNode = useCallback((viewKey: string) => (node: HTMLElement | null) => {
    if (!node) return;
    const measured = node.offsetWidth;
    if (measured > 0) tabWidthsRef.current.set(viewKey, measured);
  }, []);

  const registerTabTrigger = useCallback((viewKey: string) => (node: HTMLButtonElement | null) => {
    if (node) tabTriggerRefs.current.set(viewKey, node);
    else tabTriggerRefs.current.delete(viewKey);
  }, []);

  const resolvedWindow = tabWindow ?? { start: 0, end: visibleTabs.length };
  const directTabs = visibleTabs.slice(resolvedWindow.start, resolvedWindow.end);
  const overflowTabs = useMemo(() => [
    ...visibleTabs.slice(0, resolvedWindow.start),
    ...visibleTabs.slice(resolvedWindow.end),
  ], [resolvedWindow.end, resolvedWindow.start, visibleTabs]);

  useLayoutEffect(() => {
    if (!restoreFocusAfterCloseRef.current) return;
    const activeTrigger = activeTab ? tabTriggerRefs.current.get(activeTab.viewKey) : null;
    if (activeTrigger) {
      activeTrigger.focus();
      restoreFocusAfterCloseRef.current = false;
      return;
    }
    if (activeTab && overflowTabs.some((tab) => tab.viewKey === activeTab.viewKey)) {
      // The active window is recalculated in the preceding layout effect. Keep
      // the pending target until its real Radix trigger has mounted.
      overflowTriggerRef.current?.focus();
      return;
    }
    collapseButtonRef.current?.focus();
    restoreFocusAfterCloseRef.current = false;
  }, [activeTab, directTabs, overflowTabs]);

  const handleSelectTab = (viewKey: string) => {
    if (handleResourceAction("focus", viewKey)) return;
    setDockActiveTab(viewKey);
    persistDockMutation(activeConversationId, { action: "focus", surface_key: viewKey });
  };

  const handleTogglePin = (tab: WorkspaceDockTab) => {
    const nextPinned = !tab.pinned;
    if (handleResourceAction(nextPinned ? "pin" : "unpin", tab.viewKey)) return;
    updateDockTab(tab.viewKey, {
      pinned: nextPinned,
      ...(nextPinned ? { preview: false } : {}),
    });
    persistDockMutation(activeConversationId, {
      action: nextPinned ? "pin" : "unpin",
      surface_key: tab.viewKey,
    });
  };

  const [fullscreen, setFullscreen] = useState(false);

  if (!dockOpen) {
    return (
      <aside className="workspace-dock workspace-dock--collapsed" aria-label="工作区">
        <Tooltip>
          <TooltipTrigger asChild>
            <Button
              type="button"
              size="icon-sm"
              variant="ghost"
              className="workspace-dock__expand"
              onClick={() => setDockOpen(true)}
              aria-label="展开工作区"
            >
              <SidebarSimpleIcon size={20} mirrored aria-hidden="true" />
            </Button>
          </TooltipTrigger>
          <TooltipContent>展开工作区</TooltipContent>
        </Tooltip>
        {visibleTabs.slice(0, 4).map((tab) => (
          <Tooltip key={tab.viewKey}>
            <TooltipTrigger asChild>
              <Button
                type="button"
                size="icon-sm"
                variant="ghost"
                className="workspace-dock__rail-item"
                aria-label={dockViewTitle(tab, registry)}
                onClick={() => handleSelectTab(tab.viewKey)}
              >
                {dockTabIcon(tab, registry, dlcDockViews)}
              </Button>
            </TooltipTrigger>
            <TooltipContent>{tab.title}</TooltipContent>
          </Tooltip>
        ))}
      </aside>
    );
  }

  return (
    <Tabs value={activeTab?.viewKey ?? ""} onValueChange={handleSelectTab} asChild>
      <aside
      className="workspace-dock"
      aria-label="工作区"
      data-fullscreen={fullscreen ? "true" : undefined}
    >
      <header className="workspace-dock__tabbar">
        <Tooltip><TooltipTrigger asChild>
        <Button type="button" variant="ghost" size="icon-sm" className="workspace-dock__return-conversation"
          onClick={() => {
            const composer = document.querySelector<HTMLTextAreaElement>(".app-conversation-panel .dbfox-composer textarea:not(:disabled)");
            setDockOpen(false);
            requestAnimationFrame(() => {
              if (composer?.isConnected && !composer.closest("[inert]")) composer.focus({ preventScroll: true });
            });
          }} aria-label="返回对话">
          <ArrowLeftIcon size={20} aria-hidden="true" />
        </Button>
        </TooltipTrigger><TooltipContent>返回对话</TooltipContent></Tooltip>
        <div className="workspace-dock__tabs" ref={tabsRef}>
        <TabsList className="workspace-dock__tab-list" aria-label="工作区标签">
          {directTabs.map((tab) => {
            const active = tab.viewKey === activeTab?.viewKey;
            return (
              <div
                key={tab.viewKey}
                ref={registerTabNode(tab.viewKey)}
                className={`workspace-dock__tab ${active ? "is-active" : ""} ${tab.preview ? "is-preview" : ""}`}
              >
                <TabsTrigger
                  ref={registerTabTrigger(tab.viewKey)}
                  value={tab.viewKey}
                  className="workspace-dock__tab-main"
                  title={tab.title}
                  onClick={() => handleSelectTab(tab.viewKey)}
                  onDoubleClick={() => {
                    if (tab.preview && !handleResourceAction("update_state", tab.viewKey)) {
                      updateDockTab(tab.viewKey, { preview: false });
                    }
                  }}
                  aria-keyshortcuts={tab.closeable ? "Delete" : undefined}
                  onKeyDown={(event) => {
                    if (event.key === "Delete" && tab.closeable) {
                      event.preventDefault();
                      handleCloseTab(tab.viewKey);
                    }
                  }}
                >
                  <span className="workspace-dock__tab-icon" aria-hidden="true">
                    {dockTabIcon(tab, registry, dlcDockViews)}
                  </span>
                  <span className="workspace-dock__tab-title">{tab.title}</span>
                </TabsTrigger>
              </div>
            );
          })}
        </TabsList>
          {overflowTabs.length > 0 && (
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button
                  ref={overflowTriggerRef}
                  type="button"
                  size="icon-sm"
                  variant="ghost"
                  className="workspace-dock__overflow"
                  aria-label={`更多标签（${overflowTabs.length} 个）`}
                >
                  <DotsThreeIcon size={16} aria-hidden="true" />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                {overflowTabs.map((tab) => (
                  <DropdownMenuItem key={tab.viewKey} onClick={() => handleSelectTab(tab.viewKey)}>
                    {dockTabIcon(tab, registry, dlcDockViews)}
                    {tab.title}
                  </DropdownMenuItem>
                ))}
              </DropdownMenuContent>
            </DropdownMenu>
          )}
        </div>
        <DropdownMenu>
          <DropdownMenuTrigger asChild><Button variant="ghost" size="icon-sm" className="workspace-dock__new-tab" aria-label="新建标签页" title="新建标签页"><PlusIcon size={16} aria-hidden="true" /></Button></DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <DropdownMenuItem onClick={() => void openBrowserTab().catch(() => showToast("无法打开网页标签。", "error"))}><GlobeSimpleIcon size={16} />网页</DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
        {activeTab?.closeable ? (
          <Tooltip>
            <TooltipTrigger asChild>
              <Button type="button" size="icon-sm" variant="ghost" className="workspace-dock__close"
                aria-label={`关闭 ${activeTab.title}`} onClick={() => handleCloseTab(activeTab.viewKey)}>
                <XIcon size={16} aria-hidden="true" />
              </Button>
            </TooltipTrigger>
            <TooltipContent>关闭当前标签 · Delete</TooltipContent>
          </Tooltip>
        ) : null}
        {activeTab ? (
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                type="button"
                variant="ghost"
                size="icon-sm"
                className="workspace-dock__pin"
                data-pinned={activeTab.pinned ? "true" : undefined}
                aria-pressed={Boolean(activeTab.pinned)}
                aria-label={activeTab.pinned ? "取消固定当前标签" : "固定当前标签"}
                onClick={() => handleTogglePin(activeTab)}
              >
                <PushPinIcon size={16} aria-hidden="true" />
              </Button>
            </TooltipTrigger>
            <TooltipContent>{activeTab.pinned ? "已固定（AI 不抢占焦点）· 点击取消" : "固定标签 · 防止 AI 切换焦点"}</TooltipContent>
          </Tooltip>
        ) : null}
        <Tooltip>
          <TooltipTrigger asChild>
            <Button
              type="button"
              size="icon-sm"
              variant="ghost"
              className="workspace-dock__fullscreen"
              onClick={() => setFullscreen((value) => !value)}
              aria-label={fullscreen ? "退出工作区全屏" : "工作区全屏"}
            >
              {fullscreen ? <ArrowsInSimpleIcon size={16} aria-hidden="true" /> : <ArrowsOutSimpleIcon size={16} aria-hidden="true" />}
            </Button>
          </TooltipTrigger>
          <TooltipContent>{fullscreen ? "退出全屏" : "全屏"}</TooltipContent>
        </Tooltip>
        <Tooltip>
          <TooltipTrigger asChild>
            <Button
              ref={collapseButtonRef}
              type="button"
              size="icon-sm"
              variant="ghost"
              className="workspace-dock__collapse"
              onClick={() => {
                setFullscreen(false);
                setDockOpen(false);
              }}
              aria-label="收起工作区"
            >
              <SidebarSimpleIcon size={20} mirrored aria-hidden="true" />
            </Button>
          </TooltipTrigger>
          <TooltipContent>收起工作区</TooltipContent>
        </Tooltip>
      </header>
      {activeTab ? (
        <TabsContent className="workspace-dock__content" value={activeTab.viewKey}>
          {renderDockTab(
            activeTab,
            activeProjectId,
            activeConversationId,
            showToast,
            workbenchScopeId,
            handleAsk,
            registry,
            dlcDockViews,
          )}
        </TabsContent>
      ) : (
        <div className="workspace-dock__content">
          {renderDockTab(
            null,
            activeProjectId,
            activeConversationId,
            showToast,
            workbenchScopeId,
            handleAsk,
            registry,
            dlcDockViews,
          )}
        </div>
      )}
      </aside>
    </Tabs>
  );
}

function renderDockTab(
  tab: WorkspaceDockTab | null,
  activeProjectId: string,
  activeConversationId: string | null,
  showToast: WorkspaceDockProps["showToast"],
  workbenchScopeId: string,
  onAsk: (reference: WorkbenchReference, message?: string) => void,
  registry: DockViewRegistry,
  dlcDockViews: readonly DockViewContribution[],
) {
  if (!tab) {
    return (
      <EmptyState
        title="打开一个标签"
        description="网页、项目文件、数据库与对话成果"
        action={<Button variant="secondary" onClick={() => void openBrowserTab()}>打开网页</Button>}
      />
    );
  }

  const contribution = getDockView(tab.viewType, registry, dlcDockViews);
  if (!contribution) {
    return (
      <EmptyState
        title="未知视图"
        description={`该工作区视图类型暂无渲染器：${tab.viewType}`}
      />
    );
  }
  return (
    <div className="workspace-dock__body-slot" key={tab.viewKey}>
      {contribution.render(tab, {
        activeProjectId,
        activeConversationId,
        showToast,
        workbenchScopeId,
        onAsk,
      })}
    </div>
  );
}
