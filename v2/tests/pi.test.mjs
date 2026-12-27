import test from "node:test";
import assert from "node:assert/strict";
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { fauxProvider, fauxAssistantMessage, fauxToolCall } from "@earendil-works/pi-ai";
import { Workspace } from "../src/workspace.ts";
import { connectPi } from "../src/pi.ts";

test("Pi uses native tools across SQL, Python, app revisions and session branches",async t=>{
  const temp=join(process.cwd(),".dbfox");
  await mkdir(temp,{recursive:true});
  const root = await mkdtemp(join(temp,"test-"));
  const agentDir=process.env.PI_CODING_AGENT_DIR;
  process.env.PI_CODING_AGENT_DIR=join(root,".pi-agent");
  const w=new Workspace(root);
  const events=[];
  const model=fauxProvider({tokensPerSecond:0});
  const p=await connectPi(w,e=>events.push(e),[pi=>pi.registerProvider(model.provider)]);
  t.after(async()=>{
    await p.runtime.dispose();
    w.close();
    if (agentDir===undefined) delete process.env.PI_CODING_AGENT_DIR;
    else process.env.PI_CODING_AGENT_DIR=agentDir;
    await rm(root,{recursive:true,force:true,maxRetries:5,retryDelay:200});
  });
  await writeFile(join(root,"orders.csv"),"sku,units\nA,2\nB,3\n");
  const start=await p.state();
  assert.ok(start.tools.includes("bash") && start.tools.includes("sql_validate"));
  assert.ok(start.skills.includes("commerce-analysis"));
  await p.runtime.session.setModel(model.getModel());
  const call=(op,args)=>fauxAssistantMessage(fauxToolCall(op,args),{stopReason:"toolUse"});
  const last=()=>JSON.parse(p.runtime.session.messages.at(-1).content[0].text);
  model.setResponses([
    call("source_add",{path:"orders.csv"}),
    call("sql_validate",{sql:"select sum(units) as n from orders.data"}),
    ()=>call("sql_execute_readonly",{validation_artifact_id:last().validation_artifact_id}),
    ()=>call("python_run",{code:"result = next(iter(frames.values())) * 2",inputs:[last().id]}),
    ()=>call("publish_app",{spec:{title:"数量",blocks:[{id:"qty",title:"翻倍",type:"metric",field:"n",aggregate:"sum",source:last().id}]}}),
    fauxAssistantMessage("分析完成"),
  ]);
  await p.ask("分析订单");
  const state=await p.state();
  const published=state.messages.find(m=>m.app_id);
  assert.ok(published,JSON.stringify(state.messages));
  assert.ok(events.some(e=>e.type==="delta"));
  const {spec,pages}=await w.run("open_app",{app_id:published.app_id});
  assert.equal(Number(pages[0].rows[0][0]),10);
  const edit={spec:{...spec,title:"修订"},app_id:published.app_id,base_version:1};
  await w.run("publish_app",edit);
  await assert.rejects(w.run("publish_app",edit),/版本/);
  await p.run("fork",{});
  assert.notEqual((await p.state()).sessionId,state.sessionId);
  await p.run("switch_session",{id:state.sessionId});
  assert.equal((await p.state()).messages.at(-1).text,"分析完成");
});
