import ReactMarkdown from "react-markdown";
import type { Components, ExtraProps } from "react-markdown";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import rehypeSanitize, { defaultSchema } from "rehype-sanitize";
import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { Portal as TooltipPortal } from "@radix-ui/react-tooltip";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "../../../components/ui/tooltip";
import { remarkDbfoxCitations } from "./remarkDbfoxCitations";
import { remarkSafeBreaks } from "./remarkSafeBreaks";
import "./MarkdownContent.css";
import { artifactKind, ResourceIcon } from "../../../components/resources/resourcePresentation";
import type { ConversationArtifact } from "../../../types/conversation";
import { MAX_SURFACE_TEXT } from "../../generatedUi/protocol";
import { readBlock, type Block } from "../../generatedUi/fence";
import { openBrowserTab } from "../../browser/openBrowserTab";

const BASE_MARKDOWN_COMPONENTS: Components = {
  h1: ({ children }) => <h1 className="hifi-md-h1">{children}</h1>,
  h2: ({ children }) => <h2 className="hifi-md-h2">{children}</h2>,
  h3: ({ children }) => <h3 className="hifi-md-h3">{children}</h3>,
  p: ({ children }) => <p className="hifi-md-p">{children}</p>,
  ul: ({ children }) => <ul className="hifi-md-ul">{children}</ul>,
  ol: ({ children }) => <ol className="hifi-md-ol">{children}</ol>,
  li: ({ children }) => <li className="hifi-md-li">{children}</li>,
  strong: ({ children }) => <strong className="hifi-md-strong">{children}</strong>,
  em: ({ children }) => <em className="hifi-md-em">{children}</em>,
  code: ({ children, className }) => className?.split(" ").includes("language-math") && typeof children === "string"
    ? <Formula text={children} /> : <code className="hifi-md-code">{children}</code>,
  pre: MarkdownPre,
  blockquote: ({ children }) => <blockquote className="hifi-md-quote">{children}</blockquote>,
  table: ({ children }) => <div className="hifi-md-table-wrap"><table className="hifi-md-table">{children}</table></div>,
  img: () => null,
};

function Formula({ text }: { text: string }) {
  const target = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    const el = target.current;
    if (!el) return;
    let active = true;
    el.textContent = text;
    void import("katex").then(({ render }) => {
      if (active) render(text, el, { output: "mathml", trust: false, maxExpand: 500,
        maxSize: 16, displayMode: el.closest("pre") !== null, throwOnError: true });
    }).catch(() => { if (active) el.textContent = text; });
    return () => { active = false; };
  }, [text]);
  return <span ref={target} />;
}

const DBFOX_MARKDOWN_SCHEMA = {
  ...defaultSchema,
  tagNames: [...(defaultSchema.tagNames ?? []), "dbfox-artifact-embed"],
  attributes: {
    ...defaultSchema.attributes,
    "dbfox-artifact-embed": ["dataArtifactId"],
  },
};

interface MarkdownCitation {
  id?: string;
  artifact_id: string;
  label?: string;
  locator?: Record<string, unknown>;
}

interface ArtifactEmbedComponentProps {
  "data-artifact-id"?: string;
}

function shortCitationLabel(label: string): string {
  return label.length > 24 || /[\n*#]/.test(label) ? "数据来源" : label;
}

// The renderer types stay stable while their callbacks/metadata change. Inline
// function components here would remount focused links and embedded views.
const MarkdownRenderingContext = createContext<{
  source: string;
  streaming: boolean;
  citations: MarkdownCitation[];
  renderCitation: (citation: MarkdownCitation, index: number) => ReactNode;
  renderArtifact?: (artifactId: string) => ReactNode;
  renderInlineView?: (spec: string) => ReactNode;
  renderBlock?: (block: Block) => ReactNode;
  renderGeneratedSurface?: (spec: string, streaming: boolean) => ReactNode;
} | null>(null);

// Only a standalone, closed fence can opt in. Inspect original Markdown, not
// decoded descendants: escaped, nested, unterminated or repeated examples stay code.
function MarkdownPre({ children, node }: ExtraProps & { children?: ReactNode }) {
  const context = useContext(MarkdownRenderingContext);
  const start = node?.position?.start;
  const end = node?.position?.end.offset;
  if (context && start?.column === 1 && start.offset != null && end != null) {
    const { source, streaming } = context;
    const startAt = start.offset;
    if (context.renderBlock) {
      const block = readBlock(source, startAt, end, streaming);
      if (block) {
        const view = context.renderBlock(block);
        if (view) return view;
      }
    }
    const marker = "```dbfox-ui-v2";
    if (context.renderGeneratedSurface && source.startsWith(marker, startAt)
      && source.indexOf(marker) === source.lastIndexOf(marker)) {
      const slice = source.slice(startAt, end);
      const body = /^```dbfox-ui-v2\r?\n/.exec(slice);
      if (body) {
        const raw = slice.slice(body[0].length);
        const closed = raw.match(/^(.*?)\r?\n```$/s);
        const trailing = source.slice(end);
        if ((closed || streaming && !trailing.trim()) && raw.length <= MAX_SURFACE_TEXT + 5) {
          const view = context.renderGeneratedSurface(closed ? closed[1] + "\n" : raw + trailing, streaming);
          if (view) return view;
        }
      }
    }
    const legacy = "```dbfox-ui-v1";
    if (context.renderInlineView && !streaming && source.startsWith(legacy, startAt)
      && source.indexOf(legacy) === source.lastIndexOf(legacy)) {
      const match = /^```dbfox-ui-v1\r?\n([^\r\n]{1,512})\r?\n```$/.exec(source.slice(startAt, end));
      const view = match && context.renderInlineView(match[1]);
      if (view) return view;
    }
  }
  return <pre className="hifi-md-pre">{children}</pre>;
}

function MarkdownLink({ children, href }: { children?: ReactNode; href?: string }) {
  const context = useContext(MarkdownRenderingContext);
  const [failed, setFailed] = useState(false);
  if (!context) throw new Error("Markdown links require their rendering context");
  const prefix = "#dbfox-citation:";
  if (href?.startsWith(prefix)) {
    const index = Number(href.slice(prefix.length));
    const citation = context.citations[index];
    return citation ? context.renderCitation(citation, index) : <span>〔来源不可用〕</span>;
  }
  return <><a href={href} className="hifi-md-link" target="_blank" rel="noopener noreferrer" onClick={event => {
    if (!href || !/^https?:\/\//i.test(href) || !window.dbfoxDesktop?.browser) return;
    event.preventDefault(); setFailed(false);
    void openBrowserTab(href).catch(() => setFailed(true));
  }}>{children}</a>{failed && <span role="alert"> 无法打开网页，请关闭其他网页后重试。</span>}</>;
}

function MarkdownArtifactEmbed(properties: ArtifactEmbedComponentProps) {
  const context = useContext(MarkdownRenderingContext);
  if (!context) throw new Error("Markdown artifacts require their rendering context");
  const artifactId = String(properties["data-artifact-id"] ?? "");
  return <div className="hifi-md-artifact-embed" data-artifact-id={artifactId}>{context.renderArtifact?.(artifactId)}</div>;
}

const MARKDOWN_COMPONENTS = {
  ...BASE_MARKDOWN_COMPONENTS,
  a: MarkdownLink,
  "dbfox-artifact-embed": MarkdownArtifactEmbed,
} as Components;

export function MarkdownContent({
  content,
  streaming = false,
  className = "",
  citations = [],
  artifactRefs = [],
  onCitation,
  onEvidence,
  renderArtifact,
  renderInlineView,
  renderBlock,
  renderGeneratedSurface,
  artifacts = [],
}: {
  content: string;
  streaming?: boolean;
  className?: string;
  citations?: MarkdownCitation[];
  artifactRefs?: Array<{ artifact_id: string }>;
  onCitation?: (artifactId: string) => void;
  onEvidence?: (evidenceId: string) => void;
  renderArtifact?: (artifactId: string) => ReactNode;
  renderInlineView?: (spec: string) => ReactNode;
  renderBlock?: (block: Block) => ReactNode;
  renderGeneratedSurface?: (spec: string, streaming: boolean) => ReactNode;
  artifacts?: readonly Pick<ConversationArtifact, "id" | "type" | "title">[];
}) {
  const allowedArtifactEmbeds = artifactRefs.map((item) => item.artifact_id);
  const unreferencedCitations = citations.filter(
    (citation) => !content.includes(`{{cite:${citation.artifact_id}}}`),
  );
  const renderCitation = (citation: MarkdownCitation, index: number) => {
    const artifact = artifacts.find(item => item.id === citation.artifact_id);
    const label = artifact?.title || citation.label || "关联成果";
    const href = citation.id ? `#dbfox-evidence:${encodeURIComponent(citation.id)}` : `#dbfox-artifact:${encodeURIComponent(citation.artifact_id)}`;
    return <Tooltip key={citation.id ?? `${citation.artifact_id}-${index}`}>
      <TooltipTrigger asChild>
        <a href={href} className="hifi-md-citation" data-evidence-id={citation.id} aria-label={`查看证据：${label}`}
          onClick={event => {
            event.preventDefault();
            if (citation.id && onEvidence) onEvidence(citation.id);
            else onCitation?.(citation.artifact_id);
          }}>
          <ResourceIcon name={artifact?.title} kind={artifact ? artifactKind(artifact.type, artifact.title) : "document"} size={14} />
          <span className="hifi-md-citation__label">{artifact?.title || shortCitationLabel(label)}</span>
          <sup className="hifi-md-citation__index">{index + 1}</sup>
        </a>
      </TooltipTrigger>
      <TooltipPortal><TooltipContent className="hifi-md-citation-preview" side="top">
        <strong>{label}</strong>
        {citation.label && citation.label !== label ? <span>{citation.label}</span> : null}
        <small>在工作台查看来源</small>
      </TooltipContent></TooltipPortal>
    </Tooltip>;
  };
  return (
    <MarkdownRenderingContext.Provider value={{ source: content, streaming, citations, renderCitation, renderArtifact, renderInlineView, renderBlock, renderGeneratedSurface }}>
    <TooltipProvider delayDuration={350}><div className={`hifi-markdown-content ${className}`.trim()}>
      <ReactMarkdown
        components={MARKDOWN_COMPONENTS}
        remarkPlugins={[
          remarkGfm,
          [remarkMath, { singleDollarTextMath: false }],
          remarkSafeBreaks,
          [remarkDbfoxCitations, { citations, allowedArtifactEmbeds, streaming }],
        ]}
        rehypePlugins={[[rehypeSanitize, DBFOX_MARKDOWN_SCHEMA]]}
      >
        {content}
      </ReactMarkdown>
      {unreferencedCitations.length > 0 && (
        <nav className="hifi-md-sources" aria-label="回答证据">
          <span>证据</span>
          {unreferencedCitations.map(citation => renderCitation(citation, citations.indexOf(citation)))}
        </nav>
      )}
    </div></TooltipProvider>
    </MarkdownRenderingContext.Provider>
  );
}
