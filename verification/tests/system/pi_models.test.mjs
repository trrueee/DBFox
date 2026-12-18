import assert from "node:assert/strict";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { resolveModel } from "../../../engine/pi_host/models.mjs";

const api = "openai-responses";
const key = "verification-placeholder";
const url = "https://proxy.invalid/v1";

async function select(t, options) {
  const cwd = await mkdtemp(join(tmpdir(), "pi-model-"));
  t.after(()=>rm(cwd, {recursive:true, force:true}));
  const result = await resolveModel(cwd, {api, key, url, ...options});
  if (result.model.provider === "dbfox") {
    const config = await readFile(join(cwd, "models.json"), "utf8");
    assert.ok(!config.includes(key));
    result.definition = JSON.parse(config).providers.dbfox.models[0];
  }
  return result;
}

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
