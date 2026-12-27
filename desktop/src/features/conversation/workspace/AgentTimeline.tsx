import { lazy, Suspense, useEffect, useId, useMemo, useState } from "react";
import type { ReactNode } from "react";
import {
  CaretDownIcon,
  ClockIcon,
  CopyIcon,
  CheckIcon,
} from "@/components/icons";
import { openWorkbenchReference } from "../../resources/openWorkbenchReference";
import { ReferenceCard } from "../../../components/resources/ReferenceCard";
import { artifactKind, referenceKind, resourceLabel } from "../../../components/resources/resourcePresentation";
import { getUserErrorMessage } from "../../../lib/api/client";
import type {
  AssistantMessageItem,
  ConversationArtifact,
  ConversationRun,
  ConversationRunItem,
  FunctionCallItem,
  FunctionCallOutputItem,
  ConversationEvidence,
  UserMessageItem,
} from "../../../types/conversation";
import { AgentPlan } from "../../../components/agent-elements/AgentPlan";
import { AgentQuestion } from "../../../components/agent-elements/AgentQuestion";
import { AgentTool, AgentToolGroup } from "../../../components/agent-elements/AgentToolGroup";
import { Message, MessageAction, MessageActions, MessageContent } from "../../../components/ai-elements/message";
import { copyText } from "../../workspace/artifacts/artifactActions";
import { Alert, AlertDescription, AlertTitle, Button, Spinner } from "../../../components/ui";
import { MarkdownContent } from "../../workspace/queryResult/MarkdownContent";
import { artifactEmbedIds } from "../../workspace/queryResult/remarkDbfoxCitations";
import { ArtifactViewHost } from "../../workspace/artifacts/ArtifactViewHost";
import { toArtifactEnvelope } from "../../workspace/artifacts/artifactEnvelope";
import { ApprovalAuditCard } from "./ApprovalCard";
import {
  isPrimaryConversationArtifact,
} from "./conversationArtifactSelectors";
import { ArtifactSources } from "./ArtifactSources";
import { bindCitedSnapshot, bindSnapshot } from "./inlineSnapshot";
import { GeneratedPreview, GeneratedSurface } from "../../generatedUi/GeneratedSurface";
import { parseSurface } from "../../generatedUi/protocol";
import { InlineSnapshotView } from "./InlineSnapshotView";
import { RunOutcome } from "./RunOutcome";

const InteractiveDocument = lazy(() => import("../../generatedUi/InteractiveDocument").then(m => ({ default: m.InteractiveDocument })));

interface AgentTimelineProps {
  run: ConversationRun;
  items: ConversationRunItem[];
  artifacts: ConversationArtifact[];
  ariaLabel?: string;
  onOpenSqlConsole?: (sql?: string) => void;
  onSelectArtifact?: (artifactId: string) => void;
  onOpenEvidence?: (evidence: ConversationEvidence) => void;
  pinnedActionId?: string;
  onFocusAction?: () => void;
  resolvingQuestionId?: string | null;
  questionError?: unknown;
  onResolveQuestion?: (
    runId: string,
    questionId: string,
    response: { selected_value?: string; text?: string },
  ) => Promise<void> | void;
}

type RenderableTimelineItem =
  | { kind: "single"; item: ConversationRunItem }
  | {
      kind: "function_group";
      id: string;
      title: string;
      category: FunctionCallItem["payload"]["presentation"]["category"];
      items: FunctionCallItem[];
    };

export function AgentTimeline({
  run,
  items,
  artifacts,
  ariaLabel = "Agent 时间线",
  onOpenSqlConsole,
  onSelectArtifact,
  onOpenEvidence,
  pinnedActionId,
  onFocusAction,
  resolvingQuestionId,
  questionError,
  onResolveQuestion,
}: AgentTimelineProps) {
  const outputs = useMemo(() => {
    const map = new Map<string, FunctionCallOutputItem>();
    for (const item of items) {
      if (item.type === "function_call_output") {
        map.set(item.payload.call_id, item);
      }
    }
    return map;
  }, [items]);

  const finalAnswer = items.findLast(
    (item): item is AssistantMessageItem => item.type === "message"
      && item.payload.role === "assistant"
      && item.payload.completion_disposition != null
      && item.status !== "cancelled",
  );
  const embeddedArtifactIds = new Set(
    finalAnswer ? artifactEmbedIds(finalAnswer.payload.content) : [],
  );
  const primaryArtifacts = artifacts.filter(isPrimaryConversationArtifact);
  const capabilityArtifacts = primaryArtifacts.filter((artifact) => (
    artifact.status === "completed"
    && artifact.type.includes(".")
    && !embeddedArtifactIds.has(artifact.id)
  ));
  const preservedArtifacts = primaryArtifacts.filter(
    (artifact) => artifact.status === "completed",
  );
  const savedArtifacts = preservedArtifacts.filter(artifact => !embeddedArtifactIds.has(artifact.id)
    && !capabilityArtifacts.some(candidate => candidate.id === artifact.id));
  const acceptedAnswer = finalAnswer?.status === "completed" && run.status === "completed" && !run.cancel_requested
    && run.session_id === finalAnswer.session_id && run.id === finalAnswer.run_id ? finalAnswer : undefined;
  const citations = acceptedAnswer?.payload.evidence ?? [];
  const sources = new Map(primaryArtifacts.filter(artifact => artifact.session_id === run.session_id)
    .map(artifact => [artifact.id, artifact]));
  const evidenceArtifacts = [...new Set(citations.map(item => item.artifact_id))].flatMap(id => sources.get(id) ?? []);
  const currentItem = activeItem(items);
  const renderableItems = useMemo(() => groupTimelineItems(items), [items]);
  const workingStatus = runWorkingStatus(run.status, run.phase ?? null);

  return (
    <section className="conv-agent-timeline" aria-label={ariaLabel}>
      {renderableItems.map((entry) => {
        if (entry.kind === "function_group") {
          return (
            <AgentToolGroup
              key={entry.id}
              group={entry}
              outputs={outputs}
              runStatus={run.status}
              onSelectArtifact={onSelectArtifact}
            />
          );
        }
        const item = entry.item;
        if (item.type === "message") {
          if (item.payload.role === "user") {
            return <UserMessage key={item.id} item={item as UserMessageItem} />;
          }
          return (
            <AssistantMessage
              key={item.id}
              item={item as AssistantMessageItem}
              accepted={item === acceptedAnswer}
              unaccepted={run.status === "failed" && item.payload.phase !== "commentary"}
              artifacts={artifacts}
              onSelectArtifact={onSelectArtifact}
              onOpenEvidence={onOpenEvidence}
            />
          );
        }
        if (item.type === "function_call") {
          return (
            <AgentTool
              key={item.id}
              item={item}
              output={outputs.get(item.payload.call_id)}
              runStatus={run.status}
              onSelectArtifact={onSelectArtifact}
            />
          );
        }
        if (item.type === "plan") {
          return (
            <AgentPlan
              key={item.id}
              item={item}
              artifacts={artifacts}
              onSelectArtifact={onSelectArtifact}
            />
          );
        }
        if (item.id === pinnedActionId && onFocusAction) {
          return <button key={item.id} type="button" className="conv-attention-link" onClick={onFocusAction}>
            <span className="conv-attention-dot" aria-hidden="true" />
            {item.type === "approval" ? "等待你的批准" : "需要你的答复"}
            <CaretDownIcon size={14} aria-hidden="true" />
          </button>;
        }
        if (item.type === "approval") {
          return (
            <ApprovalAuditCard
              key={item.id}
              approval={item}
              onOpenSqlConsole={onOpenSqlConsole}
            />
          );
        }
        if (item.type === "question") {
          return (
            <AgentQuestion
              key={item.id}
              question={item}
              submitting={resolvingQuestionId === item.id}
              error={questionError}
              onRespond={(response) =>
                onResolveQuestion?.(run.id, item.id, response) ?? Promise.resolve()}
            />
          );
        }
        return null;
      })}

      <RunOutcome
        run={run}
        finalAnswer={finalAnswer}
        artifacts={artifacts}
        onSelectArtifact={onSelectArtifact}
      />
      {["created", "queued", "running"].includes(run.status) && !currentItem && (
        <div className="conv-working-status" role="status">
          {run.status === "queued"
            ? <ClockIcon aria-hidden="true" />
            : <Spinner role="presentation" aria-hidden="true" aria-label={undefined} />}
          <span>{workingStatus}</span>
          {run.status === "queued" ? <span className="conv-working-status__detail">当前任务结束后将自动开始</span> : null}
        </div>
      )}
      {finalAnswer && evidenceArtifacts.length > 0 && (
        <ArtifactSources
          artifacts={evidenceArtifacts}
          evidence={citations}
          onSelectArtifact={onSelectArtifact}
        />
      )}
      {capabilityArtifacts.length > 0 && (
        <div className="conv-agent-capability-artifacts" role="group" aria-label="本次成果">
          <h3 className="conv-result-heading">成果 <span className="conv-result-count">{capabilityArtifacts.length}</span></h3>
          <div className="conv-result-list">
          {capabilityArtifacts.map((artifact) => (
            <ArtifactResultCard key={artifact.id} artifact={artifact} onOpen={onSelectArtifact ? () => onSelectArtifact(artifact.id) : undefined}>
              <ArtifactViewHost
                artifact={toArtifactEnvelope(artifact)}
                surface="inline"
                onToast={() => undefined}
                compact
                resolveArtifact={(artifactId) => {
                  const resolved = artifacts.find((candidate) => candidate.id === artifactId);
                  return resolved ? toArtifactEnvelope(resolved) : null;
                }}
                openArtifact={(value) => onSelectArtifact?.(value.id)}
              />
            </ArtifactResultCard>
          ))}
          </div>
        </div>
      )}
      {evidenceArtifacts.length === 0 && savedArtifacts.length > 0 && (
        <ArtifactSources
          artifacts={savedArtifacts}
          kind="saved"
          onSelectArtifact={onSelectArtifact}
        />
      )}
    </section>
  );
}

function ArtifactResultCard({ artifact, onOpen, children }: { artifact: ConversationArtifact; onOpen?: () => void; children: ReactNode }) {
  const kind = artifactKind(artifact.type, artifact.title);
  const [expanded, setExpanded] = useState(["chart", "image", "audio"].includes(kind));
  const previewId = useId();
  return <section className="conv-result-card">
    <div className="conv-result-card__header">
      <ReferenceCard name={artifact.title} kind={kind} description={artifact.summary || resourceLabel(kind)} onOpen={onOpen} />
      <Button type="button" variant="ghost" size="icon-sm" className="conv-result-toggle"
        aria-label={`预览${resourceLabel(kind)}：${artifact.title}`} title={expanded ? "收起预览" : "展开预览"}
        aria-expanded={expanded} aria-controls={previewId} onClick={() => setExpanded((value) => !value)}>
        <CaretDownIcon size={16} aria-hidden="true" />
      </Button>
    </div>
    <div id={previewId} className="conv-result-preview" hidden={!expanded}>
      {expanded ? children : null}
    </div>
  </section>;
}

function runWorkingStatus(
  status: ConversationRun["status"],
  phase: ConversationRun["phase"],
): string {
  if (status === "queued") return "已排队";
  if (status === "created") return "正在准备任务";
  switch (phase) {
    case "streaming_answer":
      return "正在生成回复";
    case "preparing_tool_call":
      return "正在准备操作";
    case "executing_tool":
      return "正在执行操作";
    case "waiting_approval":
      return "等待你的确认";
    case "finalizing":
      return "正在整理结果";
    case "waiting_model":
    default:
      return "正在处理";
  }
}

function UserMessage({ item }: { item: UserMessageItem }) {
  const [previewError, setPreviewError] = useState<string | null>(null);
  return (
    <Message from="user" className="conv-message">
      <MessageContent className="conv-message-body">
        <p>{item.payload.content}</p>
        <InputReceipt delivery={item.payload.delivery} />
        <div className="conv-message-references">{(item.payload.references ?? []).map((ref, index) => {
          const reference = { label: ref.label, object: ref.object ?? undefined, authority: ref.authority ?? undefined, locator: ref.locator ?? undefined, artifactId: ref.artifact_id ?? undefined };
          return <ReferenceCard key={ref.object?.id ?? ref.artifact_id ?? index} name={ref.label} kind={referenceKind(reference)} onOpen={async () => {
            try { await openWorkbenchReference(reference, item.session_id); setPreviewError(null); }
            catch (error) { setPreviewError(getUserErrorMessage(error, "此引用暂不可预览。")); }
          }} />;
        })}</div>
        {previewError ? <p role="alert">{previewError}</p> : null}
      </MessageContent>
    </Message>
  );
}

function InputReceipt({ delivery }: { delivery: UserMessageItem["payload"]["delivery"] }) {
  if (!delivery) return null;
  const label = delivery.mode === "steer" || delivery.mode === "follow_up"
    ? delivery.status === "consumed" ? "已纳入后续处理" : delivery.status === "cancelled" ? "补充未被采用" : "补充已提交 · 等待采用"
    : delivery.mode === "respond" ? "答复已接收"
      : delivery.status === "admitted" ? "已接收 · 排队中" : null;
  return label ? <span className="conv-input-receipt" role="status">{label}</span> : null;
}

function AnswerActions({ content }: { content: string }) {
  const [copied, setCopied] = useState<boolean | null>(null);
  useEffect(() => {
    if (copied === null) return;
    const timer = window.setTimeout(() => setCopied(null), copied ? 1800 : 4500);
    return () => window.clearTimeout(timer);
  }, [copied]);
  return (
    <MessageActions>
      <MessageAction size="icon-sm" tooltip="复制回答原文" onClick={async () => setCopied(await copyText(content))}>
        {copied ? <CheckIcon size={16} aria-hidden="true" /> : <CopyIcon size={16} aria-hidden="true" />}
      </MessageAction>
      {copied !== null && <span role="status">{copied ? "已复制" : "无法写入剪贴板，请选中回答后手动复制。"}</span>}
    </MessageActions>
  );
}

function AssistantMessage({
  item,
  accepted,
  unaccepted = false,
  artifacts,
  onSelectArtifact,
  onOpenEvidence,
}: {
  item: AssistantMessageItem;
  accepted: boolean;
  unaccepted?: boolean;
  artifacts: ConversationArtifact[];
  onSelectArtifact?: (artifactId: string) => void;
  onOpenEvidence?: (evidence: ConversationEvidence) => void;
}) {
  if (item.status === "cancelled" || !item.payload.content) return null;
  const renderArtifact = (artifactId: string) => {
    const artifact = artifacts.find((candidate) => candidate.id === artifactId);
    if (!artifact) {
      return (
        <Alert className="conv-run-alert" variant="destructive" role="alert">
          <AlertTitle>嵌入工件暂不可用</AlertTitle>
          <AlertDescription>回答保留了工件引用，但当前投影未包含该工件。</AlertDescription>
        </Alert>
      );
    }
    return (
      <ArtifactViewHost
        artifact={toArtifactEnvelope(artifact)}
        surface="inline"
        onToast={() => undefined}
        compact
        resolveArtifact={(candidateId) => {
          const resolved = artifacts.find((candidate) => candidate.id === candidateId);
          return resolved ? toArtifactEnvelope(resolved) : null;
        }}
        openArtifact={(value) => onSelectArtifact?.(value.id)}
      />
    );
  };
  const message = (
    <Message
      from="assistant"
      className="conv-agent-message"
      data-phase={item.payload.completion_disposition ? "final_answer" : item.payload.phase ?? "final_answer"}
      data-streaming-reveal={item.status === "in_progress" ? "true" : undefined}
    >
      <MessageContent className="conv-answer-document">
        <MarkdownContent
          content={item.payload.content}
          streaming={item.status === "in_progress"}
          citations={item.payload.evidence}
          artifactRefs={item.payload.artifact_refs}
          onCitation={onSelectArtifact}
          onEvidence={onOpenEvidence ? evidenceId => {
            const evidence = item.payload.evidence.find(candidate => candidate.id === evidenceId);
            if (evidence) onOpenEvidence(evidence);
          } : undefined}
          renderArtifact={renderArtifact}
          renderBlock={item.payload.phase !== "commentary" && !unaccepted && (item.status === "in_progress"
            || (accepted && item.status === "completed" && item.payload.completion_disposition === "complete"))
            ? block => <Suspense fallback={<p role="status">正在载入界面…</p>}>
              <InteractiveDocument block={block} item={item} artifacts={artifacts} />
            </Suspense> : undefined}
          renderInlineView={accepted ? spec => {
            const binding = bindSnapshot(spec, item, artifacts);
            return binding ? <InlineSnapshotView key={binding.key} binding={binding} /> : null;
          } : undefined}
          renderGeneratedSurface={item.payload.role === "assistant" && item.payload.phase !== "commentary"
            && !unaccepted && (accepted || item.status === "in_progress") ? (raw, streaming) => {
            const surface = parseSurface(raw, streaming);
            if (!surface || typeof surface.source !== "number") return null;
            if (streaming) return <GeneratedPreview surface={surface} />;
            if (!accepted) return null;
            const binding = bindCitedSnapshot(surface.source, surface.version, item, artifacts);
            return binding ? <GeneratedSurface inline surface={surface} binding={binding}
              onOpenSource={onSelectArtifact ? () => onSelectArtifact(binding.id) : undefined} /> : null;
          } : undefined}
          artifacts={artifacts}
        />
      </MessageContent>
      {accepted && item.status === "completed" && item.payload.phase !== "commentary" && item.payload.content.trim() && (
        <AnswerActions content={item.payload.content} />
      )}
    </Message>
  );
  return unaccepted ? (
    <details className="conv-answer-draft">
      <summary>未交付的回答草稿</summary>
      {message}
    </details>
  ) : message;
}

function activeItem(items: ConversationRunItem[]): ConversationRunItem | undefined {
  return items.findLast((item) => ["pending", "in_progress", "waiting"].includes(item.status));
}

function groupTimelineItems(items: ConversationRunItem[]): RenderableTimelineItem[] {
  const result: RenderableTimelineItem[] = [];
  let currentGroup: FunctionCallItem[] = [];

  const flushGroup = () => {
    if (currentGroup.length === 0) return;
    const first = currentGroup[0];
    result.push({
      kind: "function_group",
      id: `group-${first.id}`,
      title: currentGroup.every(item => item.payload.presentation.title === first.payload.presentation.title)
        ? first.payload.presentation.title : "工作记录",
      category: first.payload.presentation.category,
      items: [...currentGroup],
    });
    currentGroup = [];
  };

  for (const item of items) {
    if (item.type === "function_call_output") continue;
    if (item.type === "function_call" && item.payload.presentation.visibility !== "developer") {
      currentGroup.push(item);
      continue;
    }
    flushGroup();
    result.push({ kind: "single", item });
  }
  flushGroup();

  return result;
}
