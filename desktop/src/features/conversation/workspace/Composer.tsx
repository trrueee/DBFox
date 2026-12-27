import { useState, type ReactNode } from "react";
import type { WorkbenchReference } from "../../../types/workspace";
import { PiOptions } from "./PiOptions";
import type { ConversationDeliveryMode, ConversationRun, PiInputOptions } from "../../../types/conversation";
import { UnifiedComposer } from "../../../components/agent/UnifiedComposer";
import { useAttachmentInput } from "../useAttachmentInput";
import { openWorkbenchReference } from "../../resources/openWorkbenchReference";
import { getUserErrorMessage } from "../../../lib/api/client";
import { getActiveWorkbenchKey, useWorkspaceStore } from "../../../stores/workspaceStore";

export function Composer({
  disabled,
  running,
  submitting = false,
  cancelling = false,
  cancelError,
  error,
  onSend,
  onCancel,
  references,
  onRemoveReference,
  onClearReferences,
  conversationId,
  context,
  runs,
}: {
  disabled?: string | null;
  running: boolean;
  submitting?: boolean;
  cancelling?: boolean;
  cancelError?: unknown;
  error?: unknown;
  onSend: (
    text: string,
    mode: ConversationDeliveryMode,
    references: readonly WorkbenchReference[],
    options: PiInputOptions,
  ) => Promise<void>;
  onCancel: () => Promise<void>;
  references?: readonly WorkbenchReference[];
  onRemoveReference?: (reference: WorkbenchReference) => void;
  onClearReferences?: (submittedReferences: readonly WorkbenchReference[]) => void;
  conversationId?: string;
  context?: ReactNode;
  runs?: ConversationRun[];
}) {
  const workbenchKey = useWorkspaceStore(state => getActiveWorkbenchKey(state, conversationId));
  const value = useWorkspaceStore(state => state.workbenchByConversation[workbenchKey]?.draftInput ?? "");
  const setDraftInput = useWorkspaceStore(state => state.setDraftInput);
  const setValue = (text: string) => setDraftInput(text, workbenchKey);
  const [previewError, setPreviewError] = useState<string | undefined>();
  const attachment = useAttachmentInput(async () => {
    if (!conversationId) throw new Error("当前会话不可用。");
    return conversationId;
  }, references ?? []);
  const [options, setOptions] = useState<PiInputOptions>({});
  const [deliveryMode, setDeliveryMode] = useState<ConversationDeliveryMode>("queue");
  const newRequest = !running || deliveryMode === "queue" || deliveryMode === "cancel_and_replace";
  const submit = async () => {
    const text = value.trim();
    if (!text || disabled || submitting || attachment.busy) return;
    try {
      await onSend(
        text,
        running ? deliveryMode : "queue",
        references ?? [],
        newRequest ? options : {},
      );
      if (newRequest) setOptions({});
      // Admission can finish after navigation or after the user starts a new
      // draft. Only settle the submitted draft in its original Workbench.
      const workspace = useWorkspaceStore.getState();
      if (workspace.workbenchByConversation[workbenchKey]?.draftInput === value) {
        workspace.setDraftInput("", workbenchKey);
        onClearReferences?.(references ?? []);
      }
    } catch {
      // The mutation exposes a user-facing error; preserve the draft for retry.
    }
  };
  return (
    <footer className="conv-composer" role="group" aria-label="对话输入区">
      <div className="conv-composer-rail">
        <UnifiedComposer
          value={value}
          cancelError={cancelError}
          onChange={setValue}
          context={<>{context}{newRequest && runs && <PiOptions runs={runs} value={options}
            onChange={setOptions} disabled={Boolean(disabled || submitting || attachment.busy)} />}</>}
          onSubmit={submit}
          placeholder="继续提问或补充要求…"
          ariaLabel="继续提问"
          references={references}
          onRemoveReference={(ref) => { attachment.remove(ref, conversationId); onRemoveReference?.(ref); }}
          onOpenReference={async (ref) => {
              try { await openWorkbenchReference(ref, conversationId); setPreviewError(undefined); }
              catch (error) { setPreviewError(getUserErrorMessage(error, "文件暂不可预览。")); }
          }}
          onAddAttachment={conversationId ? () => { setPreviewError(undefined); void attachment.add(); } : undefined}
          attachmentBusy={attachment.busy}
          attachmentError={previewError ?? attachment.error}
          onRetryAttachment={attachment.retryable ? () => void attachment.retry() : undefined}
          running={running}
          submitting={submitting}
          cancelling={cancelling}
          disabled={disabled}
          error={error}
          deliveryMode={deliveryMode}
          onDeliveryModeChange={setDeliveryMode}
          onCancel={() => onCancel().catch(() => undefined)}
        />
      </div>
    </footer>
  );
}
