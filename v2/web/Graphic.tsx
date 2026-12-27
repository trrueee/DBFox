import { useEffect, useRef, useState } from "react";
import { loader, parse, View } from "vega";
import { expressionInterpreter } from "vega-interpreter";
import { compile } from "vega-lite";
import { parseGrammar, type Block } from "../src/surfaces";
import type { DataPage } from "../src/types";
import { indexOf } from "./compute";

export default function Graphic({page,block}:{page:DataPage,block:Extract<Block,{type:"vega"}>}) {
  const ref=useRef<HTMLDivElement>(null);
  const [error,fail]=useState("");
  useEffect(()=>{
    const node=ref.current!;
    node.replaceChildren();
    fail("");
    let view:View|undefined;
    try {
      const grammar=parseGrammar(block.grammar);
      const columns=block.fields.map(f=>[f,indexOf(page,f)] as const);
      const values=page.rows.map(row=>Object.fromEntries(columns.map(([f,i])=>[f,row[i]])));
      const runtime=parse(compile({...grammar,data:{values}}).spec,undefined,{ast:true});
      const local=loader();
      local.load=local.sanitize=async()=>{ throw new Error("不支持外部资源"); };
      view=new View(runtime,{loader:local,renderer:"canvas",expr:expressionInterpreter,container:node,hover:true});
      view.run();
    } catch(e) {fail(String(e));}
    return ()=>{view?.finalize();};
  },[block,page]);
  return <>{error && <p role="alert">{error}</p>}<div className="scroll" ref={ref} aria-label={block.title}/></>;
}
