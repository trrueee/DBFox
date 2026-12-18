import { writeFile } from "node:fs/promises";
import { resolve } from "node:path";
import { ModelRuntime } from "@earendil-works/pi-coding-agent";

export async function resolveModel(cwd, cfg) {
  // Use the bundled Pi catalog without contacting any other provider. Only the
  // selected endpoint can receive the in-memory key, including for proxy models.
  const modelsPath = resolve(cwd,"models.json");
  const modelRuntime = await ModelRuntime.create({
    refreshOnCreate:false,allowModelNetwork:false,authPath:resolve(cwd,"auth.json"),modelsPath,
  });
  const matches = cfg.local ? [] : modelRuntime.getModels().filter(m=>m.id===cfg.model);
  const endpoint = matches.filter(m=>m.baseUrl===cfg.url);
  let model = endpoint.find(m=>m.api===cfg.api);
  if (!model) {
    const definition = {id:cfg.model};
    // The same endpoint may expose both Chat and Responses. Keep the chosen
    // wire protocol, while preserving the catalog's model capabilities.
    const candidates = endpoint.length ? endpoint : matches.filter(m=>m.api===cfg.api);
    // A proxy can share a model ID with multiple providers. Inherit only
    // unambiguous capabilities, never credentials, routing or provider headers.
    for (const field of ["contextWindow","maxTokens","reasoning","thinkingLevelMap","input","inputLimits"]) {
      const values = candidates.map(m=>m[field]);
      if (values.length && values.every(v=>JSON.stringify(v)===JSON.stringify(values[0])))
        definition[field]=values[0];
    }
    if (cfg.context) definition.contextWindow=cfg.context;
    if (cfg.tokens) definition.maxTokens=cfg.tokens;
    if (cfg.capabilities) {
      definition.reasoning=cfg.capabilities.includes("thinking");
      if (cfg.capabilities.includes("vision")) definition.input=["text","image"];
    }
    // Pi's models.json loader owns defaults for omitted custom-model fields.
    // This directory is private to this invocation. Never serialize the key.
    const config = {providers:{dbfox:{api:cfg.api,baseUrl:cfg.url,models:[definition]}}};
    await writeFile(modelsPath,JSON.stringify(config),{flag:"wx",mode:0o600});
    await modelRuntime.refresh({allowNetwork:false,providers:["dbfox"]});
    model=modelRuntime.getModel("dbfox",cfg.model);
  }
  if (!model || model.api!==cfg.api || model.baseUrl!==cfg.url) throw new Error("Invalid Pi model configuration");
  const provider = model.provider;
  await modelRuntime.setRuntimeApiKey(provider,cfg.key);
  return {modelRuntime, model};
}
