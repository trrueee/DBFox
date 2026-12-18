// Pi owns the conversation tree, provider, tool loop, compaction and steering.
// The parent owns desktop permissions, the durable projection and the vault.
import { createInterface } from "node:readline";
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

const {createAgentSession, SessionManager, DefaultResourceLoader,
  SettingsManager, createCodemodeExtension, createToolSearchExtension} =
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
    if (output !== undefined) {
      const {structuredContent,...record} = msg;
      return {...entry,message:{...record,content:[{type:"text",text:output}],details:{}}};
    }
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
const {resolveModel} = await import("./models.mjs");
const {modelRuntime,model} = await resolveModel(cwd,cfg);
const provider = model.provider;
const settings = SettingsManager.inMemory({
  defaultTools:["+codemode","+tool_search"],
  // Only pinned SSE is authorized. Do not replay an interrupted desktop request.
  enableAnalytics:false,cacheWarming:"off",transport:"sse",
  retry:{enabled:false,provider:{maxRetries:0}},
});
const cost = {input:0,output:0,cacheRead:0,cacheWrite:0};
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
    // QuickJS was stopped for approval. Pi 1.10 identifies its nested tools
    // as <callerId>/<n>. Report settlements without re-running the script.
    if (call.name==="codemode" && !result) {
      const children=cfg.resume.filter(item=>item.id.startsWith(call.id+"/"));
      const interrupted="Script interrupted for desktop interaction. Do not replay completed operations.";
      const report=live=>[interrupted,...children.map(item=>
        item.id+" "+(live && item.transient || item.output))].join("\n");
      durable.set(call.id,report(false));
      manager.appendMessage({role:"toolResult",toolCallId:call.id,toolName:call.name,
        content:[{type:"text",text:report(true)}],isError:true,timestamp:Date.now()});
      continue;
    }
    if (result?.transient) durable.set(call.id,result.output);
    manager.appendMessage({role:"toolResult",toolCallId:call.id,toolName:call.name,
      content:[{type:"text",text:result?.transient ?? result?.output ?? "Call interrupted before settlement. Check the current state before proceeding."}],
      isError:!result || result.error,timestamp:Date.now()});
  }
}

const skillRoot = fileURLToPath(new URL("../../dlcs/dbfox_data/backend/commerce/skills/",import.meta.url));
const skills = new Set();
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
async function invoke(id,name,args) {
  const reply = await rpc(()=>({type:"invoke",id,name,args,entries:checkpoint()}));
  if (reply.id!==id) fail();
  durable.set(id,reply.durable);
  return reply;
}
const {workspaceTools}=await import("./workspace.mjs");
const native=workspaceTools({cwd,catalog:cfg.tools,active:cfg.active,skills,invoke});
// Keep the ordinary discovery -> validation -> execution path immediately usable.
// Pi owns search, activation, Codemode discovery and transcript restoration.
const dataEntry = new Set(["schema_search","schema_list","schema_inspect","sql_validate","sql_execute_readonly"]);
const dataSearch = cfg.tools.find(t=>t.owner==="dbfox.data" && t.local==="schema_search");
// The script sees the same bounded observation as the model. The DLC's raw
// output model may have additional fields that must never cross this boundary.
const observationSchema = {
  type:"object",required:["status","facts","summary","artifact_ids","retryable"],
  properties:{
    status:{type:"string"},summary:{type:"string"},facts:{type:"object",additionalProperties:true},
    artifact_ids:{type:"array",items:{type:"string"}},retryable:{type:"boolean"},
    error_code:{type:"string"},error_message:{type:"string"},
  },
};
function exposure({name,owner,local}, allowed) {
  // Inactive deferred tools are still callable from Codemode.
  if (!allowed.includes(name)) return "hidden";
  if (name==="submit_answer") return "model-only";
  if (owner==="dbfox.workspace" && ["file_read","file_write","file_edit","command_run"].includes(local))
    return "deferred";
  if (!dataSearch || !allowed.includes(dataSearch.name)) return "direct";
  if (owner==="dbfox.data") return dataEntry.has(local)?"direct":"deferred";
  if (owner==="dbfox.visualization" || name.startsWith("dock_") ||
      name.startsWith("workbench_") || name.startsWith("conversation_") ||
      name==="artifact_read" || name==="update_plan") return "deferred";
  return "direct";
}
function product(pi) {
  pi.on("before_agent_start", event=>{
    // The transport directory changes on every restart and is never the
    // shell's cwd. Keep Pi's structured prompt and its native section diff.
    event.systemPromptOptions.sections.cwd = native.some(t=>t.name==="ls")
      ? ". (authorized project root; use relative paths)"
      : "No project folder currently available";
  });
  pi.on("context", ({messages})=>({
    messages:[{role:"user",content:[{type:"text",text:cfg.facts}],timestamp:Date.now()},...messages],
  }));
  function register(tool, visibility) {
    const structured = tool.owner==="dbfox.data";
    pi.registerTool({
      name:tool.name,label:tool.name,parameters:tool.parameters,description:tool.description,
      ...(structured ? {outputSchema:observationSchema} : {}),
      ...(visibility==="deferred" && tool.owner ? {namespace:{name:tool.owner}} : {}),
      exposure:visibility,
      async execute(id,args) {
        const reply = await invoke(id,tool.name,args);
        const content=[{type:"text",text:reply.output}];
        if (reply.image) content.push(reply.image);
        return {content,details:{},terminate:reply.terminal,isError:reply.error,
          ...(structured ? {structuredContent:JSON.parse(reply.output)} : {})};
      },
    });
  }
  for (const tool of cfg.tools) register(tool,exposure(tool,cfg.active));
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
      const active = new Set(pi.getActiveTools());
      for (const tool of cfg.tools) {
        const next = exposure(tool,reply.active);
        if (next===exposure(tool,cfg.active)) continue;
        register(tool,next);
        if (next==="hidden" || next==="deferred") active.delete(tool.name);
        else active.add(tool.name);
      }
      cfg.active.splice(0,cfg.active.length,...reply.active);
      pi.setActiveTools([...active]);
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
  cwd,agentDir:cwd,modelRuntime,model,
  sessionManager:manager,settingsManager:settings,resourceLoader:loader,
  customTools:native,
  // Only use SDK definitions with scoped operations. The stock local backends
  // would access the account hosting the model, including via Codemode.
  excludeTools:["read","bash","powershell","write","edit","grep","find","ls"]
    .filter(name=>!native.some(t=>t.name===name)),
});
// A closed parent pipe revokes this session even during a silent model call.
input.off("close",fail);
const abort = () => { void session.abort().finally(fail); };
input.once("close",abort);
await session.bindExtensions({onError:fail});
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
