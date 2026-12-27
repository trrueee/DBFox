import "./csp";
import { useCallback, useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { createPortal } from "react-dom";
import { Box, CalendarClock, Database, FilePlus, Folder, PanelLeft, PanelRight, Play, RefreshCw, Table2, X } from "lucide-react";
import { api, shortId, sqlName, type Analysis, type AppInfo, type Application, type AppRef, type Source, type State } from "./api";
import Catalog, { Connect } from "./Catalog";
import Chat, { type Live } from "./Chat";
import Editor from "./Editor";
import Results, { type Output } from "./Results";
import Surface, { loadApp } from "./Surface";
import { Fox } from "./ui";
import Office from "../src/Office.tsx";
import "./style.css";

const empty:State = {cwd:"",sessionId:"",model:"",models:[],busy:false,messages:[],sessions:[],tools:[],skills:[]};
const sqlStarter = "-- 选择左侧数据表，或直接编写 DuckDB SQL\nSELECT current_date AS today;";
const pythonStarter = "# 从已有结果读取 frames，返回 DataFrame 或打印文本\nimport pandas as pd\n";
type Mode = Analysis["kind"];
type Page = Mode | "app";
function Workspace() {
  const [state,setState] = useState(empty);
  const [sources,setSources] = useState<Source[]>([]);
  const [results,setResults] = useState<Analysis[]>([]);
  const [apps,setApps] = useState<AppInfo[]>([]);
  const [text,setText] = useState("");
  const [live,setLive] = useState<Live>({});
  const [offline,setOffline] = useState(false);
  const [error,setError] = useState("");
  const [adding,add] = useState(false);
  const [office,setOffice] = useState(false);
  const [left,setLeft] = useState(window.innerWidth>=950);
  const [right,setRight] = useState(window.innerWidth>=730);
  const [page,setPage] = useState<Page>("sql");
  const [app,setApp] = useState<Application>();
  const [code,setCode] = useState({sql:sqlStarter,python:pythonStarter});
  const [inputs,setInputs] = useState<string[]>([]);
  const [output,setOutput] = useState<Output>();
  const [running,setRunning] = useState(false);
  const [height,setHeight] = useState(39);
  const rev = useRef(0);
  const opened = useRef(0);
  const report = useCallback((e:unknown)=>setError(e instanceof Error ? e.message : String(e)),[]);
  useEffect(()=>{
    const compact = window.matchMedia("(max-width:949px)");
    const mobile = window.matchMedia("(max-width:729px)");
    const update = ()=>{setLeft(!compact.matches);setRight(!mobile.matches);};
    compact.addEventListener("change",update);
    mobile.addEventListener("change",update);
    return ()=>{
      compact.removeEventListener("change",update);
      mobile.removeEventListener("change",update);
    };
  },[]);
  const refresh = useCallback(()=>{
    const tick = ++rev.current;
    api<State>("state").then(s=>{
      if (tick !== rev.current) return;
      setState(s);
      if (!s.busy) setLive({});
    }).catch(report);
    Promise.all([api<Source[]>("catalog"),api<Analysis[]>("results"),api<AppInfo[]>("apps")])
      .then(([data,history,list])=>{
        if (tick !== rev.current) return;
        setSources(data);setResults(history);setApps(list);
      }).catch(report);
  },[report]);
  useEffect(()=>{
    const events = new EventSource("/events");
    events.onopen = ()=>setOffline(false);
    events.onerror = ()=>setOffline(true);
    events.onmessage = (event)=>{
      const e = JSON.parse(event.data);
      if (e.type==="refresh") {setLive({});refresh();}
      if (e.type==="delta") setLive(prev=>({...prev,text:(prev.text??"")+e.text}));
      if (e.type==="tool") setLive(prev=>({...prev,tool:e.name}));
      if (e.type==="draft") setLive(prev=>({...prev,spec:e.spec}));
      if (e.type==="error") { setLive({});report(e.text); }
    };
    return ()=>events.close();
  },[refresh,report]);
  function center(next:Page) {
    if (window.innerWidth<950) setLeft(false);
    if (window.innerWidth<730) setRight(false);
    setPage(next);
  }
  function ask(prompt:string) {
    setText(prev=>prev ? prev+"\n"+prompt : prompt);
    setRight(true);
    if (window.innerWidth<950) setLeft(false);
    requestAnimationFrame(()=>document.getElementById("prompt")?.focus());
  }
  async function openApp({app_id,version}:AppRef) {
    const id = ++opened.current;
    try {
      const a = await loadApp(app_id,version);
      if (id===opened.current) {setApp(a);center("app");}
    } catch(e) {report(e);}
  }
  function published(info:AppInfo) {refresh();void openApp(info);}
  function restore(result:Analysis) {
    setCode(prev=>({...prev,[result.kind]:result.code}));
    if (result.kind==="python") setInputs(result.inputs);
    center(result.kind);
  }
  async function openResult(id:string,offset?:number) {
    const request = ++opened.current;
    try {
      const next = await api<Output>("result_page",{id,offset:offset??0,limit:100});
      if (request!==opened.current) return;
      setOutput(next);
      if (offset===undefined) {
        const analysis = results.find(r=>r.id===id);
        if (analysis) restore(analysis);
        else center("sql");
      }
    } catch(e) {report(e);}
  }
  async function run() {
    if (page==="app" || !code[page].trim() || running) return;
    const request = ++opened.current;
    setError("");setRunning(true);
    try {
      let result:Output;
      if (page==="sql") {
        const {validation_artifact_id} = await api<{validation_artifact_id:string}>("sql_validate",{sql:code.sql});
        result = await api("sql_execute_readonly",{validation_artifact_id});
      } else result = await api("python_run",{code:code.python,inputs});
      if(request===opened.current) setOutput(result);
      refresh();
    } catch(e) {report(e);}
    finally { setRunning(false); }
  }
  async function refreshResult(id:string) {
    if (running || !confirm("将重新导入变动的数据源并依次重跑 SQL。已有 Python 结果保持不变，受影响的业务语义需要重新确认。继续？")) return;
    const request = ++opened.current;
    setRunning(true);
    try {
      const page = await api<Output>("result_refresh",{id});
      if (request===opened.current) setOutput(page);
    } catch(e) {report(e);}
    finally {refresh();setRunning(false);}
  }
  function inspectTable(name:string) {
    setCode(prev=>({...prev,sql:"SELECT *\nFROM "+name+"\nLIMIT 100;"}));
    center("sql");
  }
  function reuse(kind:Mode) {
    if (!output) return;
    if(kind==="sql") inspectTable(output.id);
    else {
      setInputs(prev=>[...new Set([...prev,output.id])]);
      setCode(prev=>({...prev,python:prev.python+"\nresult = frames['"+output.id+"'].copy()\n"}));
      center("python");
    }
  }
  const showCatalog = ()=>{if(!left && window.innerWidth<950)setRight(false);setLeft(!left);};
  const showChat = ()=>{if(!right && window.innerWidth<950)setLeft(false);setRight(!right);};
  const modal = document.querySelector("dialog[open]");
  const alert = error && <div role="alert" className="alert"><span>{error}</span>
    <button className="icon push" onClick={()=>setError("")} aria-label="关闭错误"><X/></button></div>;
  return <>
    <header className="top">
      <div className="brand"><Fox/>DBFox</div>
      <button className="icon" aria-pressed={left} title="切换数据资源" onClick={showCatalog}><PanelLeft/></button>
      <div className="row crumb" title={state.cwd}><Folder/>{state.cwd.split(/[\\/]/).at(-1) || "工作空间"}</div>
      {offline && <span role="status">正在重连…</span>}
      <button title="刷新工作空间" className="icon push" onClick={refresh}><RefreshCw/></button>
      <button title="办公与定时任务" onClick={()=>setOffice(true)}><CalendarClock/><span>办公与任务</span></button>
      <button className="icon" aria-pressed={right} title="切换 Pi 助手" onClick={showChat}><PanelRight/></button>
    </header>
    <div className="layout">
      <div className="side left" hidden={!left}>
        <Catalog sources={sources} apps={apps} results={results} add={()=>add(true)} refresh={refresh}
          inspectTable={inspectTable} openResult={openResult} openApp={openApp} ask={ask} report={report} cwd={state.cwd}/>
      </div>
      <main>
        <nav className="row">
          {(["sql","python"] as const).map(m=><button key={m} aria-pressed={page===m} onClick={()=>center(m)}>
            {m==="sql"?<Database/>:<span className="py">Py</span>}{m==="sql"?"SQL 查询":"Python"}
          </button>)}
          {app && <button aria-pressed={page==="app"} onClick={()=>center("app")}><Box/><span>{app.spec.title}</span></button>}
          {page!=="app" && <button className="primary push" onClick={run} title="Ctrl + Enter" disabled={running||!code[page].trim()}>
            <Play/>{running?"执行中…":"运行"}<kbd>Ctrl ↵</kbd>
          </button>}
        </nav>
        {app && <div className="app-window" hidden={page!=="app"}>
          <Surface key={app.app_id+app.version} app={app} saved={published} ask={ask} report={report} openResult={openResult}/>
        </div>}
        {page!=="app" && <>
          <div className="notebook" style={{height:height+"%"}}>
            {page==="python" && <div className="row wrap inputs">
              <select aria-label="添加输入" value="" onChange={e=>setInputs([...inputs,e.target.value])}>
                <option value="" disabled>+ 添加 Pandas 输入</option>
                {results.filter(r=>!inputs.includes(r.id)).map(r=><option key={r.id} value={r.id}>{shortId(r.id)} · {r.total} 行</option>)}
              </select>
              {inputs.map(id=><button title={"移除 frames['"+id+"']"} key={id} onClick={()=>setInputs(inputs.filter(x=>x!==id))}>{shortId(id)}<X/></button>)}
            </div>}
            <Editor mode={page} sources={sources} value={code[page]} onChange={v=>setCode(prev=>({...prev,[page]:v}))} run={run}/>
            <div className="row modebar">{page==="sql"?"DuckDB · 只读":"Python · 使用当前用户权限"}
              <button className="push link" onClick={()=>ask("请检查以下 "+page+" 代码。\n```"+page+"\n"+code[page]+"\n```\n")}>请 Pi 检查</button>
            </div>
          </div>
          <input type="range" className="resize" aria-label="调整编辑器高度" min={20} max={68} value={height} onChange={e=>setHeight(Number(e.target.value))}/>
          <section className="result">
            {output ? <Results key={output.id} page={output} report={report} ask={ask} load={n=>openResult(output.id,n)} restore={restore} refresh={refreshResult}
              result={results.find(r=>r.id===output.id)} reuse={reuse} published={published}/> :
              <>
                <div className="row result-bar"><Table2/><h3>查询结果</h3></div>
                <div className="empty">
                  <div className="illustration"><Table2/><Database/></div>
                  <h2>{sources.length?"运行代码查看结果":"接入第一份数据"}</h2>
                  <p>{sources.length?"在资源栏选择数据表，查看字段和业务语义。":"从文件或数据库开始，使用 SQL 与 Python 联合分析。"}</p>
                  <button className="outline" onClick={()=>add(true)}><FilePlus/>接入数据</button>
                </div>
              </>}
          </section>
        </>}
      </main>
      <div className="side right" hidden={!right}>
        <Chat state={state} refresh={refresh} live={live} report={report} text={text} setText={setText} ask={ask} openApp={openApp} openResult={openResult}/>
      </div>
    </div>
    {adding && <Connect close={()=>add(false)} report={report} cwd={state.cwd} connected={s=>{
      add(false);refresh();
      if(s.tables.length) inspectTable(sqlName(s.source_id,s.tables[0].table));
    }}/>}
    {office && <Office ask={ask} onClose={()=>setOffice(false)}/>}
    {modal && error ? createPortal(alert,modal) : alert}
  </>;
}

createRoot(document.getElementById("root")!).render(<Workspace/>);
