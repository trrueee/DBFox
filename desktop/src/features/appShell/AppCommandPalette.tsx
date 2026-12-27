import { CommandPalette } from "../../components/CommandPalette";
import {
  useAppCommands,
  type UseAppCommandsProps,
} from "./useAppCommands";
import { useConversationStore } from "../../stores/conversationStore";
import { useWorkspaceStore } from "../../stores/workspaceStore";
import { useProjectState } from "../projects/useProjectState";

interface AppCommandPaletteProps extends Omit<UseAppCommandsProps, "conversations" | "projects"> {
  onClose: () => void;
}

export function AppCommandPalette({
  onClose,
  ...commandSources
}: AppCommandPaletteProps) {
  const conversations = useConversationStore((state) => state.summaries);
  const { projects } = useProjectState(useWorkspaceStore(state => state.activeProjectId));
  const { commandItems } = useAppCommands({
    ...commandSources,
    conversations,
    projects,
  });
  return (
    <CommandPalette
      open
      onClose={onClose}
      commands={commandItems}
    />
  );
}
