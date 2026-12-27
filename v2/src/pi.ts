import {
  createAgentSessionFromServices, createAgentSessionRuntime, createAgentSessionServices,
  createCodemodeExtension, createMcpExtension, createToolSearchExtension, getAgentDir,
  SessionManager, type AgentSession, type AgentSessionEvent, type AgentSessionRuntime,
  type InlineExtension,
} from "@earendil-works/pi-coding-agent";
import { fileURLToPath } from "node:url";
import { z } from "zod";
import { register } from "./extension.ts";
import type { Workspace } from "./workspace.ts";

export type Emit = (event:{type:string;[key:string]:unknown})=>void;
const key = (m:{provider:string,id:string})=>m.provider+"/"+m.id;
const prompt = z.object({text:z.string().trim().min(1),mode:z.enum(["steer","followUp"]).optional()});

function transcript(session:AgentSession) {
  const messages = [];
  for (const m of session.messages) {
    if (m.role !== "assistant" && m.role !== "user" && m.role !== "toolResult") continue;
    const text = typeof m.content === "string" ? m.content :
      m.content.map(c=>c.type==="text"?c.text:"").join("");
    if (m.role === "toolResult") {
      const ref = m.toolName==="publish_app" && !m.isError
        ? z.object({app_id:z.string(),version:z.number()}).safeParse(m.details).data : undefined;
      messages.push({role:"tool",name:m.toolName,isError:m.isError,text:text.slice(0,2000),...ref});
    } else if (text) messages.push({role:m.role,text});
    else if (m.role==="assistant" && m.stopReason==="error")
      messages.push({role:m.role,text:"模型请求未完成，请检查 Pi 的模型配置和服务状态。"});
  }
  return messages;
}

export async function connectPi(workspace:Workspace,emit:Emit,extensions:InlineExtension[]=[]) {
  const {cwd} = workspace;
  const runtime = await createAgentSessionRuntime(async ({cwd,agentDir,sessionManager,sessionStartEvent})=>{
    const services = await createAgentSessionServices({cwd,agentDir,resourceLoaderOptions:{
      additionalSkillPaths:[fileURLToPath(new URL("../skills",import.meta.url))],
      extensionFactories:[
        createCodemodeExtension(), createToolSearchExtension(), createMcpExtension(),
        pi=>register(pi,()=>workspace),...extensions,
      ],
    }});
    return {...await createAgentSessionFromServices({services,sessionManager,sessionStartEvent}),
      services,diagnostics:services.diagnostics};
  },{cwd,agentDir:getAgentDir(),sessionManager:SessionManager.continueRecent(cwd)});
  const host = new PiHost(runtime,emit);
  const bind = async (session:AgentSession) => {
    await session.bindExtensions({});
    session.subscribe(e=>host.event(e));
  };
  runtime.setRebindSession(bind);
  await bind(runtime.session);
  return host;
}

export class PiHost {
  runtime:AgentSessionRuntime;
  emit:Emit;
  private changing = false;
  private active = 0;
  constructor(runtime:AgentSessionRuntime,emit:Emit) {
    this.runtime=runtime;
    this.emit=emit;
  }

  event(e:AgentSessionEvent) {
    if (e.type==="message_update") {
      const update = e.assistantMessageEvent;
      if (update.type==="text_delta") this.emit({type:"delta",text:update.delta});
      if (update.type==="toolcall_delta") {
        const part = update.partial.content[update.contentIndex];
        if (part?.type==="toolCall" && part.name==="publish_app" && part.arguments.spec)
          this.emit({type:"draft",spec:part.arguments.spec});
      }
    } else if (e.type==="tool_execution_start") this.emit({type:"tool",name:e.toolName});
    else if (e.type==="agent_start" || e.type==="tool_execution_end" || e.type==="message_end")
      this.emit({type:"refresh"});
  }

  get busy() {return this.changing || this.active>0 || !this.runtime.session.isIdle;}

  async state() {
    const {session,cwd} = this.runtime;
    const sessions = (await SessionManager.list(cwd)).map(s=>({id:s.id,title:(s.name||s.firstMessage||"新会话").slice(0,90)}));
    return {
      cwd,sessionId:session.sessionId, sessions, busy:this.busy, messages:transcript(session),
      model:session.model && session.model.provider!=="unknown"?key(session.model):"",models:session.modelRuntime.getAvailableSnapshot().map(key),
      skills:session.resourceLoader.getSkills().skills.map(s=>s.name),tools:session.getActiveToolNames(),
    };
  }

  async ask(text:string,mode?:"steer"|"followUp") {
    const session = this.runtime.session;
    if (this.changing || (this.busy && !mode)) throw new Error("会话正在处理其他请求");
    if (!session.model) throw new Error("请在 Pi 中配置可用模型");
    this.active++;
    try {
      await session.prompt(text,{streamingBehavior:mode});
    } finally {
      this.active--;
      this.emit({type:"refresh"});
    }
  }

  async run(op:string,args:object) {
    const {session,cwd}=this.runtime;
    if (op==="state") return this.state();
    if (op==="abort") {
      session.abortCompaction();
      await session.abort();
      return true;
    }
    if (op==="prompt") {
      const {text,mode} = prompt.parse(args);
      void this.ask(text,mode).catch(()=>this.emit({type:"error",text:"Pi 未完成请求，请检查模型授权、服务和会话状态。"}));
      return true;
    }
    if (this.busy) throw new Error("请等待本轮完成或先停止");
    this.changing = true;
    try {
      switch(op) {
        case "new_session": await this.runtime.newSession(); break;
        case "switch_session": {
          const {id}=z.object({id:z.string()}).parse(args);
          const target=(await SessionManager.list(cwd)).find(s=>s.id===id);
          if (!target) throw new Error("当前工作空间没有此会话");
          await this.runtime.switchSession(target.path,{cwdOverride:cwd});
          break;
        }
        case "fork": {
          const leaf=session.sessionManager.getLeafId();
          if (!leaf) throw new Error("请先完成一次对话");
          await this.runtime.fork(leaf,{position:"at"});
          break;
        }
        case "compact": await session.compact(); break;
        case "set_model": {
          const {model}=z.object({model:z.string()}).parse(args);
          const selected=session.modelRuntime.getAvailableSnapshot().find(m=>key(m)===model);
          if (!selected) throw new Error("模型不可用");
          await session.setModel(selected);
          break;
        }
        default: throw new Error("未知的会话操作");
      }
      return true;
    } finally {
      this.changing = false;
      this.emit({type:"refresh"});
    }
  }
}
