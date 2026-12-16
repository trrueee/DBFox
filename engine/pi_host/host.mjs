// Pi owns the conversation tree, provider, tool loop, compaction and steering.
// The parent owns desktop permissions, the durable projection and the vault.
import { createInterface } from "node:readline";
import { readFile } from "node:fs/promises";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { Agent, fetch } from "undici";

const input = createInterface({input:process.stdin});
const lines = input[Symbol.asyncIterator]();
const fail = () => process.exit(2);
input.once("close", fail);
process.on("uncaughtException", fail);
process.on("unhandledRejection", fail);
process.stdout.on("error", fail);
const send = value => process.stdout.write(JSON.stringify(value) + "\n");
async function receive() {
  const {value,done} = await lines.next();
  if (done) fail();
  return JSON.parse(value);
}
const cfg = await receive();
const entries = [];
for (let i=0; i<cfg.frames; i++) entries.push(...await receive());

// Preserve the endpoint policy's resolved IPs, TLS hostname and redirect policy.
// The provider key is never a process argument, environment variable or session entry.
const endpoint = new URL(cfg.url);
const addresses = cfg.addresses.map(address=>({address,family:address.includes(":")?6:4}));
const dispatcher = new Agent({connect:{lookup(host,options,cb) {
  if (host !== endpoint.hostname || !addresses.length) return cb(new Error("Endpoint changed"));
  return options.all ? cb(null,addresses) : cb(null,addresses[0].address,addresses[0].family);
}}});
globalThis.fetch = (resource, init) => {
  const url = resource instanceof Request ? resource.url : String(resource);
  if (url !== cfg.url + (cfg.api==="openai-responses"?"/responses":"/chat/completions")) {
    throw new Error("Unapproved endpoint");
  }
  return fetch(resource,{...init,dispatcher,redirect:"error"});
};

const {createAgentSession, ModelRuntime, SessionManager, DefaultResourceLoader,
  SettingsManager, createCodemodeExtension, createToolSearchExtension, createReadToolDefinition} =
  await import("@earendil-works/pi-coding-agent");

const cwd = process.cwd();
const manager = SessionManager.inMemory(cwd,{id:cfg.session},entries);
let offset = manager.getEntries().length;
let fresh = !entries.length;
const durable = new Map();
function checkpoint() {
  const all = manager.getEntries();
  const delta = all.slice(offset).map(entry=>{
    const msg = entry.message;
    if (msg?.role !== "toolResult") return entry;
    // Project only the durable observation; transient rows and image bytes stay out of SQLite.
    const output = durable.get(msg.toolCallId);
    if (output !== undefined) return {...entry,message:{...msg,content:[{type:"text",text:output}],details:{}}};
    if (msg.toolName==="codemode") {
      return {...entry,message:{...msg,content:[{type:"text",text:"Code execution finished. Refer to the project artifacts for results."}],details:{}}};
    }
    return entry;
  });
  if (fresh) delta.unshift(manager.getHeader());
  fresh = false;
  offset = all.length;
  return delta;
}
const provider = "dbfox";
const cost = {input:0,output:0,cacheRead:0,cacheWrite:0};
const modelRuntime = await ModelRuntime.create({
  refreshOnCreate:false,allowModelNetwork:false,authPath:resolve(cwd,"auth.json"),modelsPath:null,
});
modelRuntime.registerProvider(provider,{
  api:cfg.api,baseUrl:cfg.url,apiKey:"DBFOX_IN_MEMORY",
  models:[{id:cfg.model,name:cfg.model,reasoning:false,input:cfg.local?["text"]:["text","image"],
    cost,contextWindow:cfg.context,maxTokens:cfg.tokens,
    ...(cfg.api==="openai-completions"?{compat:{supportsDeveloperRole:false,supportsStore:false}}:{})}],
});
await modelRuntime.setRuntimeApiKey(provider,cfg.key);
const settings = SettingsManager.inMemory({
  enableAnalytics:false,cacheWarming:"off",transport:"sse",
  retry:{enabled:false,provider:{maxRetries:0}},
  compaction:{enabled:true,reserveTokens:Math.min(16384,Math.floor(cfg.context/4)),
    keepRecentTokens:Math.min(20000,Math.floor(cfg.context/3))},
});
for (const {role,content} of cfg.legacy) {
  // One-time import of existing conversations before their first native entry.
  manager.appendMessage({role,content:[{type:"text",text:content}],timestamp:Date.now(),
    ...(role==="assistant"?{api:cfg.api,provider,model:cfg.model,stopReason:"stop",
      usage:{...cost,totalTokens:0,cost:{...cost,total:0}}}:{})});
}
if (cfg.resume) {
  const messages = manager.buildSessionContext().messages;
  const last = messages.findLast(m=>m.role==="assistant");
  const settled = new Set(messages.slice(messages.lastIndexOf(last)+1).map(m=>m.toolCallId));
  for (const call of last?.content ?? []) {
    if (call.type!=="toolCall" || settled.has(call.id)) continue;
    const result = cfg.resume.find(item=>item.id===call.id);
    manager.appendMessage({role:"toolResult",toolCallId:call.id,toolName:call.name,
      content:[{type:"text",text:result?.output ?? "Call interrupted before settlement. Check the current state before proceeding."}],
      isError:!result || result.error,timestamp:Date.now()});
  }
}

const skillRoot = fileURLToPath(new URL("../../dlcs/dbfox_data/backend/commerce/skills/",import.meta.url));
const skills = new Set();
const authorize = async path=>{
  if (!skills.has(resolve(path))) throw new Error("Use project file tools for workspace documents.");
};
const read = createReadToolDefinition(cwd,{operations:{
  access:authorize,readFile:async path=>{await authorize(path);return readFile(path);},
}});
let pending = Promise.resolve();
function rpc(event) {
  // Codemode may start several calls at once. Serialize only the business IPC.
  const response = pending.then(async()=>{
    send(event());
    return receive();
  });
  pending = response.then(()=>{},fail);
  return response;
}
const boundary = text=>({continue:true,entries:[{type:"custom_message",customType:"dbfox",content:text,display:false}]});
const loadout = names=>["read","codemode","tool_search",...names];
function product(pi) {
  pi.registerTool(read);
  if (cfg.local) pi.on("before_provider_request", ({payload})=>({...payload,think:false}));
  pi.on("context", ({messages})=>({
    messages:[{role:"user",content:[{type:"text",text:cfg.facts}],timestamp:Date.now()},...messages],
  }));
  for (const tool of cfg.tools) {
    pi.registerTool({
      name:tool.name,label:tool.name,parameters:tool.parameters,description:tool.description,
      executionMode:"sequential",exposure:tool.name==="submit_answer"?"model-only":"direct",
      async execute(id,args) {
        const reply = await rpc(()=>({type:"invoke",id,name:tool.name,args,entries:checkpoint()}));
        if (reply.id!==id) fail();
        durable.set(id,reply.durable);
        const content=[{type:"text",text:reply.output}];
        if (reply.image) content.push(reply.image);
        return {content,details:{},terminate:reply.terminal};
      },
    });
  }
  pi.on("turn_start",async()=>{
    await rpc(()=>({type:"start",session:manager.getSessionId(),leaf:manager.getLeafId()}));
  });
  pi.on("message_update",({assistantMessageEvent:e})=>{
    if (["text_start","text_delta","text_end"].includes(e.type))
      send({type:e.type,index:e.contentIndex,delta:e.delta});
  });
  pi.on("message_end",({message:m})=>{
    if (m.role!=="assistant") return;
    const calls=m.content.filter(p=>p.type==="toolCall").map(({id,name,arguments:args})=>({id,name,arguments:args}));
    send({type:"turn",calls,reason:m.stopReason,usage:m.usage});
  });
  pi.on("turn_end",async()=>{
    const reply=await rpc(()=>({type:"checkpoint",entries:checkpoint()}));
    cfg.facts=reply.facts;
    if (JSON.stringify(reply.active)!==JSON.stringify(cfg.active)) {
      cfg.active=reply.active;
      pi.setActiveTools(loadout(cfg.active));
    }
    if (reply.steer.length) return boundary(reply.steer.join("\n"));
  });
  pi.on("agent_before_settle",async event=>{
    if (event.outcome!=="completed") return;
    const reply=await rpc(()=>({type:"delivery",entries:checkpoint()}));
    if (reply.feedback) return boundary(reply.feedback);
  });
}
const loader = new DefaultResourceLoader({
  cwd,agentDir:cwd,settingsManager:settings,
  // Only product-provided paths and extension factories are authorized. Ignore
  // ambient configuration in ancestors of the OS temporary directory.
  noSkills:true,noExtensions:true,noContextFiles:true,noPromptTemplates:true,noThemes:true,
  additionalSkillPaths:[skillRoot],
  appendSystemPrompt:cfg.guidance,
  extensionFactories:[product,createCodemodeExtension({models:false}),createToolSearchExtension()],
});
await loader.reload();
for (const skill of loader.getSkills().skills) skills.add(resolve(skill.filePath));
const {session}=await createAgentSession({
  cwd,agentDir:cwd,modelRuntime,model:modelRuntime.getModel(provider,cfg.model),
  sessionManager:manager,settingsManager:settings,resourceLoader:loader,
  tools:["read","codemode","tool_search",...cfg.tools.map(t=>t.name)],
  excludeTools:["bash","powershell","write","edit","grep","find","ls"],
});
// A closed parent pipe revokes this session even during a silent model call.
input.off("close",fail);
const abort = () => { void session.abort().finally(fail); };
input.once("close",abort);
await session.bindExtensions({onError:fail});
session.setActiveToolsByName(loadout(cfg.active));
try {
  if (cfg.resume) {
    await session.sendCustomMessage({customType:"dbfox",content:cfg.prompt,display:false},{triggerTurn:true});
  } else {
    await session.prompt(cfg.prompt);
  }
  await new Promise(resolve=>process.stdout.write('{"type":"finished"}\n',resolve));
} finally {
  session.dispose();
  input.off("close",abort);
  input.close();
  process.stdin.destroy();
  await dispatcher.destroy();
}
