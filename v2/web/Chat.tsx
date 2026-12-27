import { useEffect, useRef, useState } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { ArrowUp, Bot, Check, CircleAlert, CornerDownRight, GitFork, History, Maximize2, MessageSquarePlus, Minimize2, Sparkles, Square, WandSparkles } from "lucide-react";
import { api, type Application, type AppRef, type Message, type State, type Report, type Ask } from "./api";
import { Dialog } from "./ui";
import Surface, { loadApp } from "./Surface";
import type { SurfaceSpec } from "../src/surfaces";

export type Live = {text?:string,tool?:string,spec?:Partial<SurfaceSpec>};
type Props = {
  state:State, refresh:()=>void, live:Live, report:Report,
  text:string, setText:Ask, ask:Ask, openApp:(a:AppRef)=>void, openResult:(id:string)=>void,
};

function ToolMessage({m,props}:{m:Message,props:Props}) {
  const [app,setApp] = useState<Application>();
  const {app_id,version} = m;
  return <>
    <details className="tool" open={m.isError}><summary>
      {m.isError?<><CircleAlert color="#a33c1c"/>调用失败 · </>:<Check/>}{m.name || "工具结果"}
    </summary><pre>{m.text}</pre></details>
    {app_id && version && <div className="row wrap">
      <button onClick={()=>app ? setApp(undefined) : loadApp(app_id,version).then(setApp).catch(props.report)}>
        <Bot/>{app?"收起":"预览应用"}
      </button>
      <button onClick={()=>props.openApp({app_id,version})}><Maximize2/>在工作区打开</button>
    </div>}
    {app && <Surface inline app={app} ask={props.ask} report={props.report} openResult={props.openResult} saved={props.openApp}/>}
  </>;
}

const starters = [
  ["探索数据结构","请探索当前数据源，说明表之间的关系、数据粒度和可能的关联键。"],
  ["检查数据质量","请检查缺失、重复和异常值，展示受影响的字段与来源。"],
  ["生成交互应用","请围绕以下业务问题分析数据并发布可交互的应用，保留筛选条件和数据来源。\n"],
];
const markdown = (text:string) => <Markdown remarkPlugins={[remarkGfm]} skipHtml components={{
  img:({alt})=><span>{alt}</span>,
  a:({href,children})=>/^https?:\/\//.test(href??"") ? <a href={href} target="_blank" rel="noreferrer">{children}</a> : <span>{children}</span>,
}}>{text}</Markdown>;

export default function Chat(props:Props) {
  const {state,live,report,refresh,text,setText,ask} = props;
  const [history,show] = useState(false);
  const [mode,setMode] = useState("followUp");
  const [waiting,setWaiting] = useState(false);
  const log = useRef<HTMLDivElement>(null);
  const bottom = useRef(true);
  useEffect(()=>{
    const node = log.current;
    if (node && bottom.current) node.scrollTop = node.scrollHeight;
  },[state.messages,live]);
  async function command(op:string,args:object={}) {
    setWaiting(true);
    try {
      await api(op,args);
      if (op==="prompt") setText("");
      if (op==="new_session" || op==="switch_session" || op==="fork") {show(false);bottom.current=true;}
      refresh();
    } catch(e) {report(e);}
    finally {setWaiting(false);}
  }
  function send() {
    if (!text.trim() || waiting) return;
    bottom.current=true;
    void command("prompt",{text,mode:state.busy?mode:undefined});
  }
  return <aside className="chat">
    <div className="row head">
      <Sparkles className="accent"/><h2>Pi 助手</h2>
      <button title="历史会话" className="icon push" onClick={()=>show(true)}><History/></button>
      <button title="分支会话" className="icon" disabled={waiting||state.busy||!state.messages.length} onClick={()=>command("fork")}><GitFork/></button>
      <button title="压缩上下文" className="icon" disabled={waiting||state.busy||!state.messages.length} onClick={()=>command("compact")}><Minimize2/></button>
      <button title="新会话" className="icon" disabled={waiting||state.busy} onClick={()=>command("new_session")}><MessageSquarePlus/></button>
    </div>
    <div className="messages" ref={log} onScroll={e=>{
      const el=e.currentTarget;bottom.current=el.scrollHeight-el.clientHeight-el.scrollTop<60;
    }}>
      {!state.messages.length && !state.busy && !live.text && <div className="greeting">
        <div className="magic"><WandSparkles/></div>
        <h2>一起探索数据</h2>
        <p>描述你想解决的问题，或从查询结果中选择几行，交给 Pi 继续分析。</p>
        {starters.map(([title,q])=><button key={title} onClick={()=>ask(q)}>{title}<CornerDownRight className="push"/></button>)}
      </div>}
      {state.messages.map((m,i)=><section className={m.role} key={state.sessionId+"-"+i}>
        {m.role==="tool" ? <ToolMessage m={m} props={props}/> : m.role==="assistant" ? markdown(m.text) : m.text}
      </section>)}
      {live.tool && <div className="working">正在调用 {live.tool}</div>}
      {live.text && <section className="assistant">{markdown(live.text)}</section>}
      {live.spec && <section className="draft">
        <b>正在构建 · {live.spec.title || "分析应用"}</b>
        {Array.isArray(live.spec.blocks) && live.spec.blocks.map((b,i)=>
          <div key={i}>{typeof b==="object" && b && "title" in b ? String(b.title) : "…"}</div>)}
      </section>}
      {state.busy && !live.tool && <div className="working" role="status">Pi 正在处理…</div>}
    </div>
    {!state.models.length && <div className="hint">未配置可用模型。请先在 Pi 中登录或配置本地模型。</div>}
    <div className="composer">
      <textarea id="prompt" aria-label="向 Pi 提问" value={text} disabled={waiting} onChange={e=>setText(e.target.value)}
        onKeyDown={e=>{if(e.key==="Enter" && !e.shiftKey && !e.nativeEvent.isComposing){e.preventDefault();send();}}}
        placeholder="向 Pi 提问，Shift + Enter 换行" />
      {state.busy && <select aria-label="追加方式" value={mode} onChange={e=>setMode(e.target.value)}>
        <option value="followUp">任务完成后追问</option><option value="steer">立即补充指令</option>
      </select>}
      <div className="row">
        <select className="model" disabled={!state.models.length||waiting||state.busy} value={state.model || ""}
          aria-label="选择模型" onChange={e=>command("set_model",{model:e.target.value})}>
          {!state.models.includes(state.model) && <option value={state.model || ""}>{state.model || "选择模型"}</option>}
          {state.models.map(m=><option key={m}>{m}</option>)}
        </select>
        {state.skills.length>0 && <select className="skill" value="" aria-label="插入技能"
          onChange={e=>setText("/skill:"+e.target.value+" "+text)}>
          <option value="" disabled>技能</option>{state.skills.map(s=><option key={s}>{s}</option>)}
        </select>}
        {state.busy && <button className="icon" title="停止" onClick={()=>command("abort")}><Square/></button>}
        <button className="primary send push" title="发送" disabled={!text.trim()||waiting||!state.models.length} onClick={send}><ArrowUp/></button>
      </div>
    </div>
    {history && <Dialog close={()=>show(false)} title="Pi 会话">
      {state.sessions.length===0 && <p>尚无已保存会话。</p>}
      {state.sessions.map(s=><button className="full" key={s.id} disabled={waiting||state.busy||state.sessionId===s.id}
        onClick={()=>command("switch_session",{id:s.id})}>{s.title || s.id}</button>)}
    </Dialog>}
  </aside>;
}
