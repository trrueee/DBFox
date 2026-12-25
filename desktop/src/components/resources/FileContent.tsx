import { lazy, Suspense, useEffect, useState, type ReactNode } from "react";
import {
  AtIcon,
} from "@/components/icons";
import { highlightCode, classHighlighter } from "@lezer/highlight";
import { LanguageDescription } from "@codemirror/language";
import { Button } from "../ui";
import { MarkdownContent } from "../../features/workspace/queryResult/MarkdownContent";
import { fileKind, ResourceIcon } from "./resourcePresentation";
import "./file-content.css";
import { HtmlPreview } from "./HtmlPreview";
const InteractiveDocument = lazy(() => import("../../features/generatedUi/InteractiveDocument").then(m => ({ default: m.InteractiveDocument })));

type ViewMode = "preview" | "source" | "split";

function CodeContent({ name, content }: { name: string; content: string }) {
  const [highlighted, setHighlighted] = useState<{ name: string; content: string; lines: ReactNode[][] }>();
  useEffect(() => {
    let active = true;
    void import("@codemirror/language-data").then(async ({ languages }) => {
      const language = LanguageDescription.matchFilename(languages, name);
      if (!language) return;
      const support = await language.load();
      if (!active) return;
      const lines: ReactNode[][] = [[]];
      let token = 0;
      highlightCode(content, support.language.parser.parse(content), classHighlighter,
        (text, classes) => { lines.at(-1)!.push(<span key={token++} className={classes || undefined}>{text}</span>); },
        () => { lines.push([]); });
      if (active) setHighlighted({ name, content, lines });
    }).catch(() => { /* The source remains readable when a language chunk cannot load. */ });
    return () => { active = false; };
  }, [name, content]);
  const lines = highlighted?.name === name && highlighted.content === content
    ? highlighted.lines : content.split("\n").map(line => [line]);
  return <div className="file-code" role="region" aria-label={`${name} 源码`}>
    {lines.slice(0, 10_000).map((line, index) => <div className="file-code__line" key={index}>
      <span className="file-code__number" aria-hidden="true">{index + 1}</span><code>{line.length ? line : " "}</code>
    </div>)}
    {lines.length > 10_000 ? <p className="file-content__notice">当前显示前 10,000 行。</p> : null}
  </div>;
}

/** Shared read-only file surface. The owning DLC supplies the authorized bytes. */
export function FileContent({ name, content, onAsk, showIdentity = true, complete = true, htmlSourceByDefault = false, workspace }: {
  workspace?: { projectId: string; generation: string; sha256?: string };
  name: string;
  content: string;
  onAsk?: (message?: string) => void;
  showIdentity?: boolean;
  complete?: boolean;
  htmlSourceByDefault?: boolean;
}) {
  const markdown = fileKind(name) === "markdown";
  const html = /\.html?$/i.test(name);
  const rendered = markdown || (html && complete);
  const [mode, setMode] = useState<ViewMode>(html && htmlSourceByDefault ? "source" : "preview");
  const showSource = !rendered || mode !== "preview";
  const showPreview = rendered && mode !== "source";
  const tools = <>
    {rendered ? <div className="file-content__modes" role="group" aria-label={`${html ? "HTML" : "Markdown"} 查看方式`}>{(["preview", "source", "split"] as const).map(value => <Button key={value} type="button" variant="ghost" size="sm" aria-pressed={mode === value} onClick={() => setMode(value)}>{({ preview: html ? "网页" : "预览", source: "源码", split: "分栏" })[value]}</Button>)}</div> : <span className="file-content__format">{name.split(".").at(-1)?.toUpperCase() || "文本"}</span>}
    {onAsk ? <Button type="button" variant="ghost" size="icon-sm" aria-label="加入对话" title="加入对话" onClick={() => onAsk()}><AtIcon size={16} aria-hidden="true" /></Button> : null}
  </>;
  return <section className="file-content" aria-label={name}>
    {!(html && showPreview) && <header className="file-content__header">{showIdentity ? <span className="file-content__identity"><ResourceIcon name={name} size={20} /><span title={name}>{name.split(/[\\/]/).join(" › ")}</span></span> : null}
      <div className="file-content__tools">
        {tools}
      </div></header>}
    {html && !complete ? <p className="file-content__notice">内容尚未完整读取，请继续读取后预览页面。</p> : null}
    <div className={`file-content__body${rendered && mode === "split" ? " file-content__body--split" : ""}`}>
      {showSource ? <CodeContent name={name} content={content} /> : null}
      {showPreview ? html ? <HtmlPreview key={name} name={name} content={content} onAsk={onAsk} controls={tools} /> : <div className="file-content__markdown"><MarkdownContent content={content}
        renderBlock={complete ? block => block.app && (!workspace || content.trim() !== content.slice(block.offset, block.end).trim()) ? null : <Suspense fallback={null}>
          <InteractiveDocument key={name + block.offset + block.raw} workspace={workspace && { ...workspace, path: name }} block={block} />
        </Suspense> : undefined} /></div> : null}
    </div>
    {!html && <footer className="file-content__footer"><span>{markdown ? "Markdown" : "UTF-8"}</span><span>源文件只读</span></footer>}
  </section>;
}
