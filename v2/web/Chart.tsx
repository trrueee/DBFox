import { useEffect, useRef, useState } from "react";
import { View, parse } from "vega";
import { compile, type TopLevelSpec } from "vega-lite";
import { expressionInterpreter } from "vega-interpreter";
import type { ChartBlock } from "../src/surfaces";
import type { DataPage, Cell } from "../src/types";
import { indexOf } from "./compute";

type Props = {block:ChartBlock, page:DataPage, field?:string, select:(value:Cell)=>void};

export default function Chart({block,page,field,select}:Props) {
  const ref = useRef<HTMLDivElement>(null);
  const [error,fail] = useState("");
  const callback = useRef(select);
  callback.current = select;
  useEffect(() => {
    const node = ref.current!;
    let view:View | undefined;
    let observer: ResizeObserver | undefined;
    node.replaceChildren();
    fail("");
    try {
      // Alias data fields so a dotted or nested column name stays a single literal field.
      const channels = ["x","y","color","size"] as const;
      const encoding:Record<string,object> = {};
      const columns = new Map<string,number>();
      for (const key of channels) {
        const ch = block[key];
        if (!ch) continue;
        const index = indexOf(page,ch.field);
        const alias = "col" + index;
        columns.set(alias,index);
        encoding[key] = {...ch, field:alias, title:ch.field};
      }
      const source = {
        width:"container",height:225,autosize:{type:"fit",contains:"padding",resize:true},
        data:{values:page.rows.map(row => Object.fromEntries([...columns].map(([k,i])=>[k,row[i]])))},
        encoding,mark:{type:block.mark,tooltip:true,color:"#078675",cursor:field?"pointer":"default"},
        config:{font:"system-ui",view:{stroke:null},axis:{gridColor:"#edf1f1",domain:false,tickColor:"#d3d9db",labelColor:"#54656c",titleColor:"#324645"},
          range:{category:["#078675","#ef9355","#537bc3","#9f6aba","#d2ba54","#b04b59"]}},
      };
      const runtime = parse(compile(source as TopLevelSpec).spec,undefined,{ast:true});
      view = new View(runtime,{renderer:"canvas",expr:expressionInterpreter,container:node,hover:true});
      if (field) {
        const alias = "col" + indexOf(page,field);
        view.addEventListener("click",(_event,item) => {
          if (item?.mark.marktype === "group" || !item?.datum || !(alias in item.datum)) return;
          callback.current(item.datum[alias]);
        });
      }
      view.run();
      observer = new ResizeObserver(() => view?.resize().run());
      observer.observe(node);
    } catch (e) { fail(String(e)); }
    return () => { observer?.disconnect(); view?.finalize(); };
  },[page,block,field]);
  return <>{error && <p role="alert">{error}</p>}<div className="chart" ref={ref} aria-label={block.title}/></>;
}
