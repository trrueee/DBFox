import { useState } from "react";
import { Braces, ChevronLeft, ChevronRight, CodeXml, Download, Layers, ListTree, MessageCirclePlus, PanelsTopLeft, RefreshCw, Table2 } from "lucide-react";
import { api, downloadJson, shortId, type Analysis, type AppInfo, type Ask, type Report } from "./api";
import { fieldKind, type SurfaceSpec } from "../src/surfaces";
import type { DataPage } from "../src/types";
import { Dialog, display } from "./ui";

export type Output = DataPage & {stdout?:string};

export function initialSpec(page:DataPage):SurfaceSpec {
  const source = page.id;
  const labels = page.columns.find(c=>fieldKind(c.type)!=="number");
  const measure = page.columns.find(c=>fieldKind(c.type)==="number");
  const blocks:SurfaceSpec["blocks"] = [];
  if (labels && measure) {
    blocks.push(
      {type:"filter",id:"choice",title:labels.name,source,field:labels.name},
      {type:"metric",id:"average",title:measure.name+" 平均值",source,field:measure.name,aggregate:"mean"},
      {type:"chart",id:"distribution",span:2,title:measure.name+" 平均值 · 按 "+labels.name,
        mark:"bar",source,x:{field:labels.name,type:"nominal"},y:{field:measure.name,type:"quantitative",aggregate:"mean"},link:"choice"},
    );
  }
  blocks.push({type:"table",id:"detail",title:"明细",source,span:2,fields:page.columns.slice(0,16).map(c=>c.name)});
  return {title:"分析 · "+shortId(source),columns:2,blocks};
}

type Props = {
  page:Output, result?:Analysis, report:Report, ask:Ask,
  refresh:(id:string)=>void,
  load:(offset:number)=>void, reuse:(kind:Analysis["kind"])=>void, restore:(a:Analysis)=>void,
  published:(a:AppInfo)=>void,
};

export default function Results({page,result,report,ask,load,reuse,restore,published,refresh}:Props) {
  const [selected,pick] = useState<number[]>([]);
  const [detail,show] = useState(false);
  const [creating,create] = useState(false);
  const {offset,total,rows,id,columns} = page;
  const [exporting,setExporting] = useState(false);
  const [path,setPath] = useState(shortId(id)+".parquet");
  const [receipt,setReceipt] = useState("");
  const [writing,setWriting] = useState(false);
  async function exportFull() {
    setWriting(true);
    try {
      const receipt = await api<{path:string,total:number,checksum:string}>("result_export",{id,path});
      setReceipt("已导出 "+receipt.total+" 行至 "+receipt.path+" · "+receipt.checksum);
    } catch(e) {report(e);}
    finally { setWriting(false); }
  }
  const last = offset + rows.length;
  async function publish() {
    create(true);
    try {published(await api<AppInfo>("publish_app",{spec:initialSpec(page)}));}
    catch(e){report(e);}
    finally{create(false);}
  }
  return <>
    <div className="row result-bar">
      <Table2/><h3>查询结果</h3>
      <button className="link" title="查看代码和来源" onClick={()=>show(true)}><ListTree/>{shortId(id)}</button>
      <span className="push"/>
      {result?.kind==="sql" && <button className="icon" title="重新加载来源并重算 SQL" onClick={()=>refresh(id)}><RefreshCw/></button>}
      <button title="将结果作为 SQL 数据表" onClick={()=>reuse("sql")}><Braces/>SQL</button>
      <button title="将结果加入 Pandas 输入" onClick={()=>reuse("python")}><CodeXml/>Python</button>
      <button onClick={publish} disabled={creating||total>10000} title={total>10000?"请先聚合至 1 万行以内":"从当前结果创建可编辑应用"}><PanelsTopLeft/>创建应用</button>
      <button className="icon" title="导出结果" onClick={()=>setExporting(true)}><Download/></button>
    </div>
    {exporting && <Dialog title="导出结果" close={()=>setExporting(false)}>
      <p>保存全部 {total} 行到工作目录。支持 CSV、TSV、JSONL、Parquet 与 XLSX，请包含扩展名。</p>
      <form onSubmit={e=>{e.preventDefault();void exportFull();}}>
        <label>相对路径<input required value={path} onChange={e=>{setPath(e.target.value);setReceipt("");}}/></label>
        <footer className="row">
          <button type="button" onClick={()=>downloadJson(id+"-"+offset,page)}>下载当前页 JSON</button>
          <button className="primary push" disabled={writing||!path.trim()||!!receipt}>{writing?"正在写入…":"导出全部"}</button>
        </footer>
      </form>
      {receipt && <p className="path" role="status">{receipt}</p>}
    </Dialog>}
    {page.stdout && <details className="out"><summary>Python 输出</summary><pre>{page.stdout}</pre></details>}
    <div className="grid scroll">
      <table>
        <thead><tr><th>#</th>{columns.map(c=><th key={c.name}>{c.name}<small>{c.type}</small></th>)}</tr></thead>
        <tbody>{rows.map((row,i)=>{
          const n = offset+i+1;
          const checked = selected.includes(n);
          return <tr key={n} className={checked?"checked":""}>
            <td><label><input type="checkbox" aria-label={"选中第 "+n+" 行"} checked={checked}
              onChange={()=>pick(checked ? selected.filter(k=>k!==n) : [...selected,n])}/>{n}</label></td>
            {row.map((cell,j)=><td key={j} title={String(cell)}>{display(cell)}</td>)}
          </tr>;
        })}</tbody>
      </table>
      {!rows.length && <p className="muted">查询成功，结果为空。</p>}
    </div>
    <div className="row page-bar">
      <button className="accent" onClick={()=>ask("请基于结果 "+id+(selected.length?" 的第 "+selected.join("、")+" 行（从 1 开始）":"")+" 继续分析。\n")}>
        <MessageCirclePlus/>{selected.length?"追问 "+selected.length+" 行":"追问结果"}
      </button>
      <span className="push muted">{total ? offset+1+"–"+last+" / " : ""}{total.toLocaleString()} 行</span>
      <button className="icon" disabled={!offset} onClick={()=>load(Math.max(0,offset-100))} aria-label="上一页"><ChevronLeft/></button>
      <button className="icon" disabled={last>=total} onClick={()=>load(last)} aria-label="下一页"><ChevronRight/></button>
    </div>
    {detail && <Dialog title="结果与来源" close={()=>show(false)}>
      <div className="row"><Layers/>{id}</div>
      {result ? <>
        <p>{result.created_at} · {result.total} 行</p>
        <p>{[...result.sources,...result.inputs].join(" · ") || "无登记输入"}</p>
        {result.refreshed_from && <p>重算来源 · {result.refreshed_from}</p>}
        {Object.entries(result.revisions??{}).map(([name,revision])=><p key={name}>{name} · {revision}</p>)}
        <code>{result.path}</code><pre>{result.code}</pre>
        <button className="primary" onClick={()=>{restore(result);show(false);}}>在编辑器中打开</button>
      </> : <p>暂无运行元数据。</p>}
    </Dialog>}
  </>;
}
