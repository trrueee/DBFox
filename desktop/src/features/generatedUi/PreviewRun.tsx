import { useEffect, useEffectEvent, useRef, useState } from "react";
import type { AppPreview } from "../../lib/api/generated/types.gen";
import { z } from "zod";
import { LiveApp, type SourceInfo } from "./LiveApp";
import { header, record, type State } from "./template";
import "./interactive.css";

// A fresh instance, never the live conversation's controls, grants or data.
export function PreviewRun({ request, finish }: { request: AppPreview; finish: (report:string) => void }) {
  const [state, setState] = useState<State>();
  const done = useRef(false);
  const complete = (report:string) => {
    if (done.current) return;
    done.current = true;
    finish(report);
  };
  const timeout = useEffectEvent(() => complete("Preview timed out. No successful interaction confirmed."));
  useEffect(() => {
    const timer = setTimeout(timeout, 30000);
    return () => clearTimeout(timer);
  }, []);
  const first = request.source.indexOf("\n");
  let meta, data;
  const sources: Record<string, SourceInfo> = {};
  try {
    meta = header.parse(JSON.parse(request.source.slice(0,first)));
    if (meta.computed) throw Error();
    const specs = {...(meta.fields ? {rows:meta} : {}), ...meta.sources};
    data = z.record(z.string(),z.array(record)).parse(JSON.parse(request.fixtures ?? "{}"));
    if (Object.keys(data).length !== Object.keys(specs).length) throw Error();
    for (const [alias,spec] of Object.entries(specs)) {
      const rows = data[alias];
      const fields = [...(spec.fields ?? []), ...Object.keys(spec.measures ?? {})];
      if (!rows || rows.some(row => Object.keys(row).length !== fields.length ||
        fields.some(field => !Object.hasOwn(row,field) ||
          (typeof row[field] === "number" && Number.isInteger(row[field]) && !Number.isSafeInteger(row[field]))))) throw Error();
      sources[alias] = {status:"ready", delivery:spec.query ? "complete" : spec.delivery ?? "page",
        version:"synthetic", page:1, returned:rows.length, total:rows.length, complete:true};
    }
  } catch {
    return <InvalidHeader finish={complete}/>;
  }
  const initial = meta.state;
  function patch(message:string) {
    try {
      const changes = JSON.parse(message);
      if (!changes || typeof changes !== "object" || Array.isArray(changes) ||
          Object.keys(changes).some(k => !Object.hasOwn(initial,k)) ||
          !header.safeParse({state:{...initial,...changes}}).success) throw Error();
      setState(current => ({...current ?? initial,...changes}));
    } catch { complete("Invalid dbfox.setState patch. Check declared parameter names and types."); }
  }
  return <div className="gui-preview" inert>
    <div data-preview-width={request.width}>
      <LiveApp title={meta.title} body={request.source.slice(first+1)} input={{state:state ?? initial,data,sources}}
        inline height={meta.height ?? 850} read={() => complete("Static preview cannot refresh or page data.")}
        patch={patch} vega={!!meta.libraries?.includes("vega")}
        preview={{actions:request.actions,finish:complete}}/>
    </div>
  </div>;
}

function InvalidHeader({finish}:{finish:(message:string)=>void}) {
  useEffect(() => finish("Invalid header or fixtures. Supply one array per data alias with exactly the projected fields."), [finish]);
  return null;
}
