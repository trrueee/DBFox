import { useEffect, useState } from "react";
import { Box, Braces, ChevronRight, Database, FilePlus2, FileSpreadsheet, FolderOpen, Plus, Search, Table2, Trash2 } from "lucide-react";
import { api, shortId, sqlName, type Analysis, type AppInfo, type Match, type Source, type Ask, type Report } from "./api";
import { Dialog, display } from "./ui";
import type { Cell } from "../src/types";

type Props = {
  sources:Source[], apps:AppInfo[], results:Analysis[], add:()=>void, refresh:()=>void,
  inspectTable:(name:string)=>void, openResult:(id:string)=>void, openApp:(info:AppInfo)=>void,
  ask:Ask, report:Report, cwd:string,
};

type Schema = {source_id:string,table:string,columns:Source["tables"][number]["columns"],
  knowledge:{column:string,term:string,description:string}[],keys:string[],
  relations:{column:string,source_id:string,table:string,target_column:string,kind:string}[]};

export function Connect({close,connected,report,cwd}:{close:()=>void,connected:(source:Source)=>void,report:Report,cwd:string}) {
  const [files,setFiles] = useState<string[]>([]);
  const [path,setPath] = useState("");
  const [id,setId] = useState("");
  const [busy,setBusy] = useState(false);
  useEffect(()=>{api<string[]>("files").then(setFiles).catch(report);},[report]);
  async function submit() {
    setBusy(true);
    try { connected(await api<Source>("source_add",{path:path.trim(),source_id:id.trim()||undefined})); }
    catch(e) { setBusy(false);report(e); }
  }
  return <Dialog title="接入数据" close={close}>
    <p className="muted">从工作目录选择文件，或输入相对路径。支持 CSV、TSV、Excel、JSON、Parquet、SQLite 和 DuckDB。可输入 Parquet 文件夹路径，一次接入多张表。</p>
    <div className="row path"><FolderOpen/>{cwd}</div>
    <form onSubmit={e=>{e.preventDefault();void submit();}}>
      <label>文件路径<input required value={path} placeholder="例如 sales/orders.parquet" onChange={e=>setPath(e.target.value)}/></label>
      <div className="files">
        {files.filter(f=>f.toLowerCase().includes(path.toLowerCase())).map(file=>
          <button className={file===path?"active":""} type="button" key={file} onClick={()=>setPath(file)}><FileSpreadsheet/>{file}</button>)}
      </div>
      <label>来源名称<input value={id} placeholder="可选，留空自动生成" onChange={e=>setId(e.target.value)}/></label>
      <footer className="row"><button className="push" type="button" onClick={close}>取消</button>
        <button className="primary" disabled={busy||!path.trim()}><FilePlus2/>{busy?"正在接入…":"接入并查看"}</button></footer>
    </form>
  </Dialog>;
}

function Inspect({schema,setSchema,props}:{schema:Schema,setSchema:(s?:Schema)=>void,props:Props}) {
  const {table,source_id,columns,knowledge,keys,relations} = schema;
  const name = sqlName(source_id,table);
  const [column,setColumn] = useState(columns[0]?.name??"");
  const [term,setTerm] = useState("");
  const [description,setDescription] = useState("");
  const [profile,setProfile] = useState<{column:string,total:number,nulls:number,approx_distinct:number,min:Cell,max:Cell,top:{value:Cell,count:number}[]}>();
  const [loading,setLoading] = useState(false);
  function inspect() {
    setLoading(true);
    api<NonNullable<typeof profile>>("column_profile",{source_id,table,column,limit:6})
      .then(p=>setProfile({...p,column})).catch(props.report).finally(()=>setLoading(false));
  }
  function change(args:object) {
    api<Schema>("knowledge_set",{source_id,table,...args}).then(s=>{
      setSchema(s);
      setTerm("");
      setDescription("");
    }).catch(props.report);
  }
  return <Dialog title={source_id+"."+table} close={()=>setSchema()}>
    <div className="row">
      <span className="muted">{columns.length} 个字段</span>
      <button className="push" onClick={()=>{props.ask("请检查 "+name+" 的粒度和数据质量。");setSchema();}}>请 Pi 分析</button>
      <button className="primary" onClick={()=>{props.inspectTable(name);setSchema();}}>在 SQL 中打开</button>
    </div>
    <div className="fields scroll"><table>
      <thead><tr><th>字段</th><th>类型</th><th>关系</th></tr></thead>
      <tbody>{columns.map(c=><tr key={c.name}>
        <td><button className="link" onClick={()=>setColumn(c.name)}>{c.name}</button></td><td>{c.type}</td>
        <td>{keys.includes(c.name) && "主键 "}
          {relations.filter(r=>r.column===c.name).map((r,i)=>
            <div key={i}>{r.kind==="foreign_key"?"外键":"候选"} → {r.source_id}.{r.table}.{r.target_column}</div>)}
        </td>
      </tr>)}</tbody>
    </table></div>
    <div className="row">
      <select aria-label="字段" value={column} onChange={e=>setColumn(e.target.value)}>{columns.map(c=><option key={c.name}>{c.name}</option>)}</select>
      <button className="push outline" disabled={loading} onClick={inspect}>{loading?"统计中…":"查看字段分布"}</button>
    </div>
    {profile && profile.column===column && <div className="path">
      <b>{profile.total} 行 · {profile.nulls} 个空值 · 约 {profile.approx_distinct} 个不同值</b>
      <div>最小值 {display(profile.min)} · 最大值 {display(profile.max)}</div>
      {profile.top.map((t,i)=><div className="row" key={i}>{display(t.value)}<span className="push">{t.count} 次</span></div>)}
    </div>}
    <h3>业务语义 · {column}</h3>
    {knowledge.map((k,i)=><div key={i} className="row">
      <b>{k.term}</b>{k.column} · {k.description}
      <button className="icon push" title="撤回" onClick={()=>change({column:k.column,term:k.term,remove:true})}><Trash2/></button>
    </div>)}
    <form onSubmit={e=>{e.preventDefault();change({column,term,description});}}>
      <div className="row">
        <label>业务词<input required value={term} onChange={e=>setTerm(e.target.value)} placeholder="如 实收金额"/></label>
      </div>
      <label>口径说明<input value={description} onChange={e=>setDescription(e.target.value)} placeholder="含税范围、退货或其他约定"/></label>
      <footer className="row"><button className="primary push" disabled={!term.trim()}>确认语义</button></footer>
    </form>
  </Dialog>;
}

export default function Catalog(props:Props) {
  const {sources,apps,add,refresh,results,openResult,openApp,report} = props;
  const [query,setQuery] = useState("");
  const [hits,setHits] = useState<Match[]>([]);
  const [schema,setSchema] = useState<Schema>();
  useEffect(()=>{
    if (!query.trim()) return;
    let active = true;
    const timer = setTimeout(()=>api<Match[]>("schema_search",{query}).then(rows=>{if(active)setHits(rows);}).catch(report),240);
    return ()=>{ active=false;clearTimeout(timer); };
  },[query,sources,schema,report]);
  function inspect(source_id:string,table:string) {
    api<Schema>("schema_inspect",{source_id,table}).then(setSchema).catch(report);
  }
  function remove(source_id:string) {
    if (confirm("从工作空间移除来源 "+source_id+"？原文件将保留。")) {
      api("source_remove",{source_id}).then(refresh).catch(report);
    }
  }
  return <aside className="catalog">
    <div className="row"><h2>数据资源</h2><button title="接入数据" className="icon push" onClick={add}><Plus/></button></div>
    <label className="search row"><Search/><input aria-label="搜索数据" value={query} onChange={e=>setQuery(e.target.value)} type="search" placeholder="搜索表、字段或业务词"/></label>
    <section className="nav">
      {query.trim() ? <>
        {!hits.length && <p className="muted">没有匹配项</p>}
        {hits.map((hit,i)=><button className="hit" key={i} onClick={()=>inspect(hit.source_id,hit.table)}>
          <b>{hit.source_id}.{hit.table}</b><span>{hit.column}</span><small>{hit.reasons.join(" · ")}</small>
        </button>)}
      </> : <>
        <h3>数据源 <small>{sources.length}</small></h3>
        {sources.map(s=><details open key={s.source_id}>
          <summary title={s.path}><ChevronRight/><Database/><span>{s.source_id}</span>
            <button className="icon push" title="移除来源" onClick={e=>{e.preventDefault();remove(s.source_id);}}><Trash2/></button>
          </summary>
          {s.tables.map(t=><button className="tree" key={t.table} onClick={()=>inspect(s.source_id,t.table)}>
            <Table2/><span>{t.table}</span><small className="push">{t.columns.length}</small>
          </button>)}
        </details>)}
        {!sources.length && <button className="connect" onClick={add}><Plus/>添加数据源</button>}
      </>}
      <h3>分析应用 <small>{new Set(apps.map(a=>a.app_id)).size}</small></h3>
      {apps.map(a=><button key={a.app_id+a.version} onClick={()=>openApp(a)}>
        <Box/><span>{a.title}</span><small className="push">v{a.version}</small>
      </button>)}
      {!apps.length && <p className="muted">发布的应用会保存在这里</p>}
      <h3>结果历史 <small>{results.length}</small></h3>
      {results.map(r=><button className="history" key={r.id} title={r.code} onClick={()=>openResult(r.id)}>
        <Braces/><span>{r.code.trim().split("\n").find(s=>s.trim() && !s.startsWith("--") && !s.startsWith("#")) || shortId(r.id)}
          <small>{shortId(r.id)} · {r.total.toLocaleString()} 行</small>
        </span>
      </button>)}
      {!results.length && <p className="muted">运行查询后查看历史</p>}
    </section>
    {schema && <Inspect schema={schema} setSchema={setSchema} props={props}/>}
  </aside>;
}
