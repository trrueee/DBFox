import assert from "node:assert/strict";
import {mkdir, mkdtemp, rm, writeFile} from "node:fs/promises";
import {tmpdir} from "node:os";
import {dirname, join} from "node:path";
import test from "node:test";
import {setTimeout as delay} from "node:timers/promises";
import {createAgentSession, SessionManager, SettingsManager} from "../../../engine/pi_host/node_modules/@earendil-works/pi-coding-agent/dist/index.js";
import {loadResources, resourceSettings} from "../../../engine/pi_host/resources.mjs";
import {resolveModel} from "../../../engine/pi_host/models.mjs";

async function fixture(t) {
  const root=await mkdtemp(join(tmpdir(),"pi-resources-"));
  const cwd=join(root,"transport"), profile=join(root,"profile"), skillRoot=join(root,"builtin");
  const previous=process.env.PI_CODING_AGENT_DIR;
  process.env.PI_CODING_AGENT_DIR=cwd;
  t.after(async()=>{
    if (previous===undefined) delete process.env.PI_CODING_AGENT_DIR;
    else process.env.PI_CODING_AGENT_DIR=previous;
    await rm(root,{recursive:true,force:true});
  });
  const put=async (file,data)=>{
    const path=join(profile,file);
    await mkdir(dirname(path),{recursive:true});
    await writeFile(path,typeof data==="string" ? data : JSON.stringify(data));
  };
  await mkdir(cwd);
  await mkdir(skillRoot);
  const skills=new Set();
  const load=async (raw={})=>{
    const settingsManager=SettingsManager.inMemory(await resourceSettings(profile,raw),{projectTrusted:false});
    const loader=await loadResources({cwd,profile,skillRoot,skills,settingsManager,
      guidance:["desktop"],extensionFactories:[pi=>pi.registerCommand("desktop",{handler:async()=>{}})]});
    return {loader,settingsManager};
  };
  return {cwd,profile,skills,put,load};
}

test("Pi discovers profile resources, ignores ambient project code, and loads approved packages",async t=>{
  const {profile,put,load,skills}=await fixture(t);
  await put("../AGENTS.md","ambient");
  await put("../transport/.pi/extensions/bad.js",'throw Error("ambient")');
  await put("AGENTS.md","profile context");
  await put("APPEND_SYSTEM.md","user appendix");
  await put("prompts/review.md","Review $1");
  await put("skills/review/SKILL.md","---\nname: review\ndescription: Review work\n---\nReview.");
  await put("extensions/user.js",'export default pi=>pi.registerCommand("hello",{handler:async()=>{}})');
  await put("bundle/package.json",{name:"local",pi:{extensions:["index.js"]}});
  await put("bundle/index.js",'export default pi=>pi.registerCommand("bundle",{handler:async()=>{}})');
  const config={packages:["./bundle"]};
  const commands=loader=>loader.getExtensions().extensions.flatMap(e=>[...e.commands.keys()]).sort();
  const {loader}=await load(config);
  assert.deepEqual(commands(loader),["desktop"]);
  assert.deepEqual(loader.getAgentsFiles().agentsFiles.map(f=>f.content),["profile context"]);
  assert.ok(skills.has(join(profile,"skills/review/SKILL.md")));
  assert.deepEqual(loader.getAppendSystemPrompt(),["user appendix","desktop"]);
  assert.ok(loader.getPrompts().prompts.some(p=>p.name==="review"));
  await put("trust.json",{extensions:true});
  assert.deepEqual(commands((await load(config)).loader),["bundle","desktop","hello"]);
  await assert.rejects(load({packages:["npm:uninstalled"]}),/offline/);
  await put("trust.json",{});
  assert.deepEqual(commands((await load(config)).loader),["desktop"]);
});

test("trusted stdio MCP uses Pi discovery and shutdown, no implicit HTTP",async t=>{
  const {cwd,put,load}=await fixture(t);
  await put("mcp.json",{mcpServers:{example:{url:"https://invalid.example"}}});
  await load();
  await put("trust.json",{mcp:true});
  await assert.rejects(load(),/stdio/);
  const script=`
    require("node:readline").createInterface({input:process.stdin}).on("line",line=>{
      const {method,id,params}=JSON.parse(line);
      if(id===undefined) return;
      const result=method==="initialize" ?
        {protocolVersion:params.protocolVersion,capabilities:{tools:{}},serverInfo:{name:"fixture",version:"1"}} :
        {tools:[{name:"probe",description:"fixture",inputSchema:{type:"object",properties:{}}}]};
      console.log(JSON.stringify({jsonrpc:"2.0",id,result}));
    });`;
  await put("mcp.json",{mcpServers:{example:{command:process.execPath,args:["-e",script],exposure:"direct"}}});
  const {loader,settingsManager}=await load();
  const runtime=await resolveModel(cwd,{model:"local",local:true,key:"placeholder",url:"http://127.0.0.1:1/v1",api:"openai-responses"});
  const {session}=await createAgentSession({cwd,agentDir:cwd,settingsManager,...runtime,
    resourceLoader:loader,sessionManager:SessionManager.inMemory()});
  try {
    await session.bindExtensions({});
    for(let n=0;n<100 && !session.getActiveToolNames().includes("mcp__example__probe");n++) await delay(50);
    assert.ok(session.getActiveToolNames().includes("mcp__example__probe"));
  } finally {
    await session.extensionRunner.emit({type:"session_shutdown",reason:"quit"});
    session.dispose();
  }
});
