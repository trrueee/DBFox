import assert from "node:assert/strict";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { resolveModel, sessionSettings } from "../../../engine/pi_host/models.mjs";

const api = "openai-responses";
const key = "verification-placeholder";
const url = "https://proxy.invalid/v1";

async function select(t, options) {
  const cwd = await mkdtemp(join(tmpdir(), "pi-model-"));
  t.after(()=>rm(cwd, {recursive:true, force:true}));
  const result = await resolveModel(cwd, {api, key, url, ...options});
  result.cwd=cwd;
  if (result.model.provider === "dbfox") {
    const config = await readFile(join(cwd, "models.json"), "utf8");
    assert.ok(!config.includes(key));
    result.definition = JSON.parse(config).providers.dbfox.models[0];
  }
  return result;
}

async function privateProfile(t,file,data) {
  const dir=await mkdtemp(join(tmpdir(),"pi-user-"));
  t.after(()=>rm(dir,{recursive:true,force:true}));
  await writeFile(join(dir,file),JSON.stringify(data));
  return dir;
}

test("private model profile applies only to the chosen provider endpoint and strips credentials",async t=>{
  const profile=await privateProfile(t,"models.json",{providers:{
    office:{baseUrl:url,api,apiKey:"!never-execute",headers:{"X-Test":"$NEVER"},
      models:[{id:"deployment",contextWindow:99999,reasoning:true,samplingParams:{temperature:0.25}}]},
    spare:{baseUrl:"https://other.invalid",api,models:[{id:"deployment",contextWindow:12345}]},
  }});
  const {model,cwd}=await select(t,{model:"deployment",profile});
  assert.equal(model.provider,"office");
  assert.equal(model.contextWindow,99999);
  assert.equal(model.reasoning,true);
  assert.equal(model.samplingParams.temperature,0.25);
  const projection=await readFile(join(cwd,"models.json"),"utf8");
  assert.doesNotMatch(projection,/never-execute|NEVER|spare|verification-placeholder/);
  assert.equal((await select(t,{model:"deployment",profile,local:true})).model.provider,"dbfox");
});

test("native per-model overrides retain catalog metadata",async t=>{
  const profile=await privateProfile(t,"models.json",{providers:{
    openai:{modelOverrides:{"gpt-4.1":{maxTokens:8000}}},
  }});
  const {model}=await select(t,{model:"gpt-4.1",url:"https://api.openai.com/v1",profile});
  assert.equal(model.maxTokens,8000);
  assert.ok(model.contextWindow>=1_000_000);
});

test("native thinking, queues and compaction respect explicit choices without opening host execution",async t=>{
  const profile=await privateProfile(t,"settings.json",{
    defaultThinkingLevel:"medium",modelThinkingLevels:{"office/deployment":"high"},
    steeringMode:"all",compaction:{enabled:false},shellCommandPrefix:"unsafe",retry:{enabled:true},
  });
  const settings=await sessionSettings(profile);
  assert.equal(settings.getDefaultThinkingLevel(),"medium");
  assert.equal(settings.getModelThinkingLevel("office","deployment"),"high");
  assert.equal(settings.getSteeringMode(),"all");
  assert.equal(settings.getCompactionSettings().enabled,false);
  assert.equal(settings.getShellCommandPrefix(),undefined);
  assert.equal(settings.isProjectTrusted(),false);
  assert.equal(settings.getRetryEnabled(),true);
  assert.ok(settings.getDefaultTools().includes("codemode"));
});

test("exact endpoint uses Pi catalog and a proxy retains the same window without changing routes", async t=>{
  const {model,modelRuntime} = await select(t,{model:"gpt-4.1",url:"https://api.openai.com/v1"});
  assert.equal(model.provider,"openai");
  assert.deepEqual(model,modelRuntime.getModel("openai",model.id));
  assert.ok(model.contextWindow >= 1_000_000);
  const chat = await select(t,{model:model.id, url:model.baseUrl, api:"openai-completions"});
  assert.equal(chat.model.api,"openai-completions");
  assert.equal(chat.model.contextWindow,model.contextWindow);
  const proxy = await select(t,{model:model.id});
  assert.equal(proxy.model.baseUrl,url);
  assert.equal(proxy.model.provider,"dbfox");
  assert.equal(proxy.model.contextWindow,model.contextWindow);
  assert.equal(proxy.model.maxTokens,model.maxTokens);
});

test("unknown model gets native defaults without prefix guessing", async t=>{
  const {model,definition} = await select(t,{model:"gpt-4.1-unlisted-deployment"});
  assert.deepEqual(definition,{id:model.id});
  assert.ok(model.maxTokens>0 && model.contextWindow>0);
});

test("local service capabilities and explicit profile values stay independent", async t=>{
  const options = {local:true,model:"custom:local",context:1048576,capabilities:["thinking","vision"]};
  const {model,definition} = await select(t,options);
  assert.equal(model.reasoning,true);
  assert.deepEqual(model.input,["text","image"]);
  assert.equal(model.contextWindow,options.context);
  assert.ok(!("maxTokens" in definition));
  const explicit = await select(t,{...options,tokens:50000});
  assert.equal(explicit.model.maxTokens,50000);
});
