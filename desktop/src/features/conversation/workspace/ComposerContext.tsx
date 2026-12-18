import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  CheckIcon,
  CaretDownIcon,
  FolderSimpleIcon,
  CircleNotchIcon,
  PlusIcon,
  ArrowsClockwiseIcon,
  GearIcon,
  MonitorIcon,
} from "@/components/icons";
import { Button, DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "../../../components/ui";
import { useWorkspaceStore } from "../../../stores/workspaceStore";
import { useProjectState } from "../../projects/useProjectState";
import { useSavedApiConfig } from "../../../hooks/useSavedApiConfig";
import { saveStoredApiConfig } from "../../../lib/llmConfig";
import { detectProviderFromBaseUrl, findProvider, isLocalLlmBaseUrl, providerPresetProtocol } from "../../../lib/llmProviders";
import { listLlmModels } from "../../../lib/api/agent";
import { localModelQuery } from "../../../lib/api/localModel";
import { getUserErrorMessage } from "../../../lib/api/client";

export function ComposerContext({ busy = false, onOpenComputer }: { busy?: boolean; onOpenComputer?: () => void | Promise<void> }) {
  const projectId = useWorkspaceStore(state => state.activeProjectId);
  const setActiveProject = useWorkspaceStore(state => state.setActiveProject);
  const openSettings = useWorkspaceStore(state => state.openSettings);
  const openProjectCreate = useWorkspaceStore(state => state.openProjectCreate);
  const { projects, activeProject } = useProjectState(projectId);
  const config = useSavedApiConfig();
  const pi = config.pi?.find(account => account.active);
  const modelStatus = useQuery(localModelQuery);
  const [modelOpen, setModelOpen] = useState(false);
  const [openingComputer, setOpeningComputer] = useState(false);
  const [computerError, setComputerError] = useState<string>();
  const isLocalEndpoint = isLocalLlmBaseUrl(config.apiBase);
  const canListModels = Boolean(config.credentialId) || isLocalEndpoint;
  const models = useQuery({
    queryKey: ["llm-models", config.apiBase, config.credentialId],
    enabled: modelStatus.data?.mode === "remote" && modelOpen && canListModels,
    queryFn: async () => {
      const result = await listLlmModels(config.credentialId, config.apiBase);
      if (!result.ok) throw new Error(result.error_message || "模型列表暂不可用。");
      return [...new Set((result.models ?? []).map(model => model.id))];
    },
    retry: false,
    staleTime: 5 * 60 * 1000,
  });
  const presetModels = detectProviderFromBaseUrl(config.apiBase)?.models ?? [];
  const options = [...new Set([config.modelName, ...(models.data ?? []), ...presetModels].filter(Boolean))];
  const ollamaProvider = findProvider("ollama");

  return <>
    {onOpenComputer && <Button type="button" variant="ghost" size="sm" className="dbfox-composer__context"
      disabled={busy || openingComputer} title="选择浏览器或共享窗口" onClick={async event => {
        event.stopPropagation(); setComputerError(undefined); setOpeningComputer(true);
        try { await onOpenComputer(); } catch (error) { setComputerError(getUserErrorMessage(error, "电脑工作台暂不可用。")); }
        finally { setOpeningComputer(false); }
      }}><MonitorIcon size={16} aria-hidden="true" /><span>{openingComputer ? "正在打开…" : "电脑"}</span></Button>}
    {computerError && <span role="alert">{computerError}</span>}
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button type="button" variant="ghost" size="sm" className="dbfox-composer__context dbfox-composer__project"
          disabled={busy} aria-label={`当前项目：${activeProject?.name ?? "选择项目"}`} title={activeProject?.name ?? "选择项目"}
          onClick={event => event.stopPropagation()}>
          <FolderSimpleIcon size={16} aria-hidden="true" />
          <span>{activeProject?.name ?? "选择项目"}</span><CaretDownIcon size={16} aria-hidden="true" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="dbfox-composer__context-menu">
        {projects.map(project => <DropdownMenuItem key={project.id} onSelect={() => setActiveProject(project.id)}>
          <FolderSimpleIcon size={16} aria-hidden="true" /><span>{project.name}</span>
          {project.id === projectId ? <CheckIcon size={16} aria-hidden="true" /> : null}
        </DropdownMenuItem>)}
        <DropdownMenuSeparator />
        <DropdownMenuItem onSelect={openProjectCreate}><PlusIcon size={16} aria-hidden="true" />打开文件夹</DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
    {pi ? (
      <Button type="button" variant="ghost" size="sm" className="dbfox-composer__context dbfox-composer__model"
        disabled={busy} title={`${pi.provider} / ${pi.model}`}
        onClick={event => { event.stopPropagation(); openSettings("model"); }}>
        <span>{pi.provider} · {pi.model}</span>
      </Button>
    ) : modelStatus.data?.mode === "local" ? (
      <Button type="button" variant="ghost" size="sm" className="dbfox-composer__context dbfox-composer__model"
        aria-label={`本地模型：${modelStatus.data.model ?? "不可用"}`}
        title={modelStatus.data.error_message || modelStatus.data.model || "本地模型设置"}
        onClick={event => { event.stopPropagation(); openSettings("model"); }}>
        <span>本地 · {modelStatus.data.model || "不可用"}</span>
      </Button>
    ) : modelStatus.data?.mode === "remote" ? <DropdownMenu open={modelOpen} onOpenChange={setModelOpen}>
      <DropdownMenuTrigger asChild>
        <Button type="button" variant="ghost" size="sm" className="dbfox-composer__context dbfox-composer__model"
          disabled={busy} aria-label={`当前模型：${config.modelName || (canListModels ? (isLocalEndpoint ? "本地默认" : "服务默认") : "配置模型")}`}
          title="选择下一条消息使用的模型" onClick={event => event.stopPropagation()}>
          <span>{config.modelName || (canListModels ? (isLocalEndpoint ? "本地默认" : "服务默认") : "配置模型")}</span><CaretDownIcon size={16} aria-hidden="true" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="dbfox-composer__context-menu dbfox-composer__model-menu">
        {canListModels ? <>
          <DropdownMenuItem onSelect={() => saveStoredApiConfig({ ...config, modelName: "" })}>
            <span>{isLocalEndpoint ? "本地默认" : "服务默认"}</span>{!config.modelName ? <CheckIcon size={16} aria-hidden="true" /> : null}
          </DropdownMenuItem>
          {options.map(model => <DropdownMenuItem key={model} onSelect={() => saveStoredApiConfig({ ...config, modelName: model })}>
            <span>{model}</span>{config.modelName === model ? <CheckIcon size={16} aria-hidden="true" /> : null}
          </DropdownMenuItem>)}
          {models.isFetching ? <div className="dbfox-composer__model-status" role="status"><CircleNotchIcon size={16} className="dbfox-composer__loading" aria-hidden="true" />正在获取模型…</div> : null}
          {models.isError ? <div className="dbfox-composer__model-status" role="alert">{getUserErrorMessage(models.error, "模型列表暂不可用。")}</div> : null}
          <DropdownMenuItem disabled={models.isFetching} onSelect={event => { event.preventDefault(); void models.refetch(); }}>
            <ArrowsClockwiseIcon size={16} aria-hidden="true" />{models.isError ? "重试获取模型" : "刷新模型列表"}
          </DropdownMenuItem>
          <DropdownMenuSeparator />
        </> : null}
        {ollamaProvider && !isLocalEndpoint ? (
          <DropdownMenuItem onSelect={() => saveStoredApiConfig({
            ...config,
            apiBase: ollamaProvider.baseUrl,
            provider: providerPresetProtocol(ollamaProvider),
            modelName: "",
          })}>
            <span>切换到本地 AI（Ollama）</span>
          </DropdownMenuItem>
        ) : null}
        <DropdownMenuItem onSelect={() => openSettings("model")}><GearIcon size={16} aria-hidden="true" />模型服务设置</DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu> : null}
  </>;
}
