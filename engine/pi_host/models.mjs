import { readFile, writeFile } from "node:fs/promises";
import { resolve } from "node:path";
import { ModelRuntime, SettingsManager } from "@earendil-works/pi-coding-agent";
import { InMemoryCredentialStore } from "@earendil-works/pi-ai";
import { resourceSettings } from "./resources.mjs";

async function configuration(profile, file) {
  if (!profile) return {};
  try {
    const value = JSON.parse((await readFile(resolve(profile,file),"utf8")).replace(/^\uFEFF/,""));
    if (value && typeof value==="object" && !Array.isArray(value)) return value;
  } catch (error) {
    if (error.code==="ENOENT") return {};
  }
  throw Error("Invalid Pi "+file);
}

function pick(value, fields) {
  return Object.fromEntries(fields.filter(field=>Object.hasOwn(value,field)).map(field=>[field,value[field]]));
}

export async function sessionSettings(profile, native=false) {
  // Never inherit shell commands, project trust, arbitrary package paths or account settings.
  const raw=await configuration(profile,"settings.json");
  const options=pick(raw,[
    "defaultThinkingLevel","modelThinkingLevels","thinkingBudgets","compaction","branchSummary",
    "steeringMode","followUpMode","images","codemode","enableSkillCommands","httpIdleTimeoutMs",
    "defaultTools","retry",
  ]);
  return SettingsManager.inMemory({
    defaultTools:["+codemode","+tool_search"],...options,...await resourceSettings(profile,raw),
    enableAnalytics:false,cacheWarming:"off",
    ...(native ? pick(raw,["transport"]) : {
      // The endpoint-pinned compatibility route cannot use alternate transports.
      transport:"sse",
    }),
  },{projectTrusted:false});
}

// Only pass model metadata to Pi. In particular, Pi headers and apiKey may
// resolve shell commands. A profile is never a route or credential grant.
function capabilities(entry) {
  const selected=pick(entry,["name","reasoning","thinkingLevelMap","input","inputLimits",
    "cost","promptCache","contextWindow","maxTokens","compat","samplingParams","samplingParamsByThinkingLevel"]);
  for (const params of [selected.samplingParams,...Object.values(selected.samplingParamsByThinkingLevel ?? {})]) {
    if (!params) continue;
    for (const key of ["model","messages","input","instructions","tools","tool_choice","stream","store",
      "authorization","headers","apiKey","__proto__","constructor","prototype"]) {
      if (Object.hasOwn(params,key)) throw Error("Invalid Pi sampling parameters");
    }
  }
  return selected;
}

function selectedProfile(providers, cfg, catalog) {
  const matches=[];
  for (const [provider,source] of Object.entries(providers)) {
    const builtin=provider===catalog?.provider;
    const entry=source.models?.find(m=>m.id===cfg.model);
    const override=source.modelOverrides?.[cfg.model];
    if (!entry && (!builtin || !override)) continue;
    const baseUrl=entry?.baseUrl ?? source.baseUrl ?? (builtin ? catalog.baseUrl : undefined);
    const api=entry?.api ?? source.api ?? (builtin ? catalog.api : undefined);
    if (baseUrl!==cfg.url || api!==cfg.api) continue;
    if (["__proto__","constructor","prototype"].includes(provider)) throw Error("Invalid Pi provider");
    const config={};
    if (source.compat) config.compat=source.compat;
    if (entry) Object.assign(config,{baseUrl,api,models:[{id:cfg.model,...capabilities(entry)}]});
    if (override) config.modelOverrides={[cfg.model]:capabilities(override)};
    matches.push({provider,config});
  }
  if (matches.length>1) throw Error("Ambiguous Pi provider configuration");
  return matches[0];
}

export async function nativeRuntime(credentials=new InMemoryCredentialStore()) {
  return ModelRuntime.create({credentials,modelsPath:null,allowModelNetwork:false,refreshOnCreate:false});
}

export function loginMethods(provider) {
  const methods=[];
  if (provider?.auth?.apiKey?.login) methods.push("api_key");
  if (provider?.auth?.oauth?.login) methods.push("oauth");
  return methods;
}

// Pi serializes token rotation per provider. The parent serializes desktop
// processes and stores the replacement in the OS vault.
class DesktopCredentials extends InMemoryCredentialStore {
  onRotation;
  modify(provider,fn,options) {
    return super.modify(provider,async current=>{
      const next=await fn(current);
      if (current?.type==="oauth" && next?.type==="oauth" && next!==current)
        this.onRotation(provider,next);
      return next;
    },options);
  }
}

export async function resolveModel(cwd, cfg, onRotation) {
  if (cfg.native) {
    const credentials=new DesktopCredentials();
    credentials.onRotation=onRotation;
    const {provider,credential}=cfg;
    const modelRuntime=await nativeRuntime(credentials);
    const model=modelRuntime.getModel(provider,cfg.model);
    if (!model || !loginMethods(modelRuntime.getProvider(provider)).includes(credential?.type))
      throw Error("Invalid Pi provider selection");
    await credentials.modify(provider,async()=>credential);
    await modelRuntime.refresh({allowNetwork:false,providers:[provider]});
    const available=modelRuntime.getModel(provider,cfg.model);
    if (!available) throw Error("Pi model unavailable");
    return {modelRuntime,model:available};
  }
  // Use the bundled Pi catalog without contacting any other provider. Only the
  // selected endpoint can receive the in-memory key, including for proxy models.
  const modelsPath = resolve(cwd,"models.json");
  const modelRuntime = await ModelRuntime.create({
    refreshOnCreate:false,allowModelNetwork:false,credentials:new InMemoryCredentialStore(),modelsPath,
  });
  const matches = cfg.local ? [] : modelRuntime.getModels().filter(m=>m.id===cfg.model);
  const endpoint = matches.filter(m=>m.baseUrl===cfg.url);
  let model = endpoint.find(m=>m.api===cfg.api);
  const profile=cfg.local ? undefined :
    selectedProfile((await configuration(cfg.profile,"models.json")).providers ?? {},cfg,model);
  if (!model && !profile) {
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
    await load("dbfox",{api:cfg.api,baseUrl:cfg.url,models:[definition]});
  } else if (profile) {
    await load(profile.provider,profile.config);
  }
  async function load(provider,config) {
    await writeFile(modelsPath,JSON.stringify({providers:{[provider]:config}}),{flag:"wx",mode:0o600});
    await modelRuntime.refresh({allowNetwork:false,providers:[provider]});
    if (modelRuntime.getError()) throw Error("Invalid Pi model profile");
    model=modelRuntime.getModel(provider,cfg.model);
  }
  if (!model || model.api!==cfg.api || model.baseUrl!==cfg.url) throw new Error("Invalid Pi model configuration");
  const provider = model.provider;
  await modelRuntime.setRuntimeApiKey(provider,cfg.key);
  return {modelRuntime, model};
}
