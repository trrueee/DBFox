import { useEffect, useState, type ReactNode } from "react";
import { Button, LoadingState } from "../ui";
import { createDesktopHtmlPreview, releaseDesktopHtmlPreview } from "../../lib/desktopHost";
import { BrowserSurface } from "../../features/browser/BrowserSurface";

/** File HTML uses the same native browser; feedback becomes a reviewed draft. */
export function HtmlPreview({ content, name, onAsk, onParameters, controls }: { content: string; name: string; onAsk?: (message?: string) => void; onParameters?: (message: string) => void; controls?: ReactNode }) {
  const [state, setState] = useState<{ content: string; id: string; url: string }>();
  const [failure, setFailure] = useState<{ content: string; message: string }>();
  const [attempt, setAttempt] = useState(0);
  const active = state?.content === content ? state : null;
  useEffect(() => {
    let cancelled = false;
    let identity: string | undefined;
    void createDesktopHtmlPreview(content).then(result => {
      identity = result.id;
      if (cancelled) { void releaseDesktopHtmlPreview(result.id).catch(() => undefined); return; }
      setState({ content, ...result });
    }).catch(() => {
      if (!cancelled) setFailure({ content, message: "HTML 预览暂不可用，可以重试或切换源码查看。" });
    });
    return () => { cancelled = true; if (identity) void releaseDesktopHtmlPreview(identity).catch(() => undefined); };
  }, [content, attempt]);
  if (failure?.content === content && !active) return <div className="file-content__notice" role="alert">
    <p>{failure.message}</p><Button variant="ghost" size="sm" onClick={() => { setFailure(undefined); setAttempt(n => n + 1); }}>重试预览</Button>
  </div>;
  if (!active) return <LoadingState label="正在准备页面预览" />;
  return <BrowserSurface key={active.id} id={`html:${active.id}`} url={active.url} name={name}
    document onAsk={onAsk} onParameters={onParameters} controls={controls} />;
}
