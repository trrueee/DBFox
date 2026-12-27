import type { ReactNode } from "react";
import { Button, Toolbar, ToolbarButton } from "../../components/ui";
import { useToast } from "../../components/toastState";
import { getUserErrorMessage } from "../../lib/api/client";
import { useDlcStore } from "../dlc/extensionStore";
import { openProjectWorkbench } from "../resources/ProjectWorkbench";

import type { WorkbenchReference } from "../../types/workspace";
import { AskInputBox } from "./smartQuery/AskInputBox";
import "./SmartQueryHome.css";

interface SmartQueryHomeProps {
  askInputValue: string;
  onAskInputChange: (value: string) => void;
  onSubmitAsk: () => void;
  projectId?: string;
  references?: readonly WorkbenchReference[];
  onRemoveReference?: (reference: WorkbenchReference) => void;
  feedback?: ReactNode;
  onAddAttachment?: () => void;
  onOpenReference?: (reference: WorkbenchReference) => void;
  attachmentBusy?: boolean;
  submitting?: boolean;
  attachmentError?: string;
  onRetryAttachment?: () => void;
  context?: ReactNode;
}

export function SmartQueryHome({
  askInputValue,
  onAskInputChange,
  onSubmitAsk,
  projectId,
  references,
  onRemoveReference,
  feedback,
  onAddAttachment, onOpenReference, attachmentBusy, attachmentError, onRetryAttachment,
  context, submitting,
}: SmartQueryHomeProps) {
  const connectors = useDlcStore(state => state.contributions.connectors);
  const { toast } = useToast();
  return (
    <div className="smart-query-home">
      <div className="smart-query-home__content">
        <header className="smart-query-home__heading">
          <h1>今天想分析什么？</h1>
        </header>

        <AskInputBox
          value={askInputValue}
          onChange={onAskInputChange}
          onSubmit={onSubmitAsk}
          projectId={projectId}
          context={context}
          submitting={submitting}
          references={references}
          onRemoveReference={onRemoveReference}
          onOpenReference={onOpenReference}
          onAddAttachment={onAddAttachment}
          attachmentBusy={attachmentBusy}
          attachmentError={attachmentError}
          onRetryAttachment={onRetryAttachment}
        />

        {projectId && connectors.length > 0 && (
          <Toolbar className="smart-query-home__resources" aria-label="项目资源">
            {connectors.map(connector => (
              <ToolbarButton asChild key={connector.id}>
                <Button type="button" variant="outline" size="sm" onClick={async () => {
                  try { await openProjectWorkbench(connector, projectId); }
                  catch (error) { toast(getUserErrorMessage(error, `无法打开${connector.title}，请重试。`), "error"); }
                }}>
                  {connector.icon}<span>查看{connector.title}</span>
                </Button>
              </ToolbarButton>
            ))}
          </Toolbar>
        )}
        {feedback}
      </div>
    </div>
  );
}
