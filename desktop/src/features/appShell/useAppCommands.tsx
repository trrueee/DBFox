import { useMemo } from "react";
import {
  PulseIcon,
  BrainIcon,
  FoldersIcon,
  ChatCircleIcon,
  PaletteIcon,
  PlusIcon,
} from "@/components/icons";
import type { CommandItem } from "../../components/CommandPalette";
import type { ConversationSummary } from "../../types/conversation";
import type { AppSettingsSection } from "../../types/settings";

export interface UseAppCommandsProps {
  conversations: ConversationSummary[];
  projects?: readonly { id: string; name: string }[];
  showSmartQueryHome: () => void;
  showProjectOverview: (projectId?: string) => void;
  openConversation: (conversationId: string, projectId: string) => void;
  openSettings: (section?: AppSettingsSection) => void;
}

export function useAppCommands({
  conversations,
  projects,
  showSmartQueryHome,
  showProjectOverview,
  openConversation,
  openSettings,
}: UseAppCommandsProps) {
  const commandItems = useMemo<CommandItem[]>(() => {
    const items: CommandItem[] = [
      {
        id: "new-task",
        name: "新任务",
        category: "前往",
        icon: <PlusIcon size={16} />,
        action: () => showSmartQueryHome(),
      },
      {
        id: "project-context",
        name: "项目管理",
        description: "配置项目资源，查看最近工作",
        category: "前往",
        icon: <FoldersIcon size={16} />,
        action: () => showProjectOverview(),
      },
      {
        id: "appearance-settings",
        name: "外观与字号设置",
        category: "设置",
        icon: <PaletteIcon size={16} />,
        action: () => openSettings("appearance"),
      },
      {
        id: "llm-config",
        name: "模型服务设置",
        category: "设置",
        icon: <BrainIcon size={16} />,
        action: () => openSettings("model"),
      },
      {
        id: "diagnostics-logs",
        name: "系统诊断",
        category: "设置",
        icon: <PulseIcon size={16} />,
        action: () => openSettings("diagnostics"),
      },
    ];
    const names = new Map(projects?.map(project => [project.id, project.name]));
    names.forEach((name, id) => items.push({
      id: `project-${id}`,
      name,
      category: "项目",
      icon: <FoldersIcon size={16} />,
      action: () => showProjectOverview(id),
    }));
    conversations.forEach((conversation) => {
      const projectId = conversation.project_id;
      if (!projectId || !names.has(projectId)) return;
      items.push({
        id: `conversation-${conversation.id}`,
        name: conversation.title || "新对话",
        description: `${names.get(projectId)} · ${conversationCommandDescription(conversation)}`,
        category: "对话",
        icon: <ChatCircleIcon size={16} />,
        action: () => openConversation(conversation.id, projectId),
      });
    });

    return items;
  }, [
    conversations,
    projects,
    showSmartQueryHome,
    showProjectOverview,
    openConversation,
    openSettings,
  ]);

  return { commandItems };
}

function conversationCommandDescription(conversation: ConversationSummary) {
  const lastMessage = conversation.last_message?.trim();
  if (lastMessage && lastMessage !== conversation.title.trim()) return lastMessage;
  const updatedAt = new Date(conversation.updated_at || "");
  if (Number.isNaN(updatedAt.getTime())) return "继续这段对话";
  return `上次更新于 ${updatedAt.toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  })}`;
}
