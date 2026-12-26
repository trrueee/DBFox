import { useEffect, useEffectEvent, useRef, useState } from "react";
import type { AppPreview } from "../../lib/api/generated/types.gen";
import { LiveApp } from "./LiveApp";
import { header, type State } from "./template";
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
  let meta;
  try {
    meta = header.parse(JSON.parse(request.source.slice(0,first)));
    if (meta.fields || meta.computed || meta.sources || meta.libraries) throw Error();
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
    <div style={{width:request.width}}>
      <LiveApp title={meta.title} body={request.source.slice(first+1)} input={{state:state ?? initial,data:{},sources:{}}}
        inline height={meta.height ?? 850} read={() => {}} patch={patch} vega={false}
        preview={{actions:request.actions,finish:complete}}/>
    </div>
  </div>;
}

function InvalidHeader({finish}:{finish:(message:string)=>void}) {
  useEffect(() => finish("Invalid header. Use a standalone dbfox-app with no bindings or libraries."), [finish]);
  return null;
}
