// The installed Pi loader owns discovery, package manifests, resource filters
// and extension activation. The desktop owns trust and the private profile.
import {readFile, writeFile} from "node:fs/promises";
import {isAbsolute, join, resolve} from "node:path";
import {createMcpExtension, DefaultResourceLoader, getAgentDir} from "@earendil-works/pi-coding-agent";

async function optional(path) {
  try {
    return (await readFile(path,"utf8")).replace(/^\uFEFF/,"");
  } catch (error) {
    if (error.code==="ENOENT") return undefined;
    throw error;
  }
}

async function trustPolicy(profile) {
  if (!profile) return {};
  const text=await optional(join(profile,"trust.json"));
  return text ? JSON.parse(text) : {};
}

// User-scope paths resolve relative to agentDir. Do not let a missing npm
// package or git checkout cause an unattended install at session startup.
export async function resourceSettings(profile, raw={}) {
  const trusted=(await trustPolicy(profile)).extensions===true;
  const resources={};
  for (const key of trusted ? ["skills","prompts","extensions"] : ["skills","prompts"]) {
    if (Array.isArray(raw[key])) resources[key]=raw[key];
  }
  if (trusted && Array.isArray(raw.packages)) {
    for (const pkg of raw.packages) {
      const source=typeof pkg==="string" ? pkg : pkg.source;
      if (!isAbsolute(source) && !source.startsWith("./"))
        throw Error("Install Pi packages offline and use a local path in settings.json.");
    }
    resources.packages=raw.packages;
  }
  return resources;
}

// Use Pi's own config parser, transport, namespace and lifecycle. The per-run
// agent directory is separate from the durable profile and its credentials.
async function enableMcp(profile,cwd) {
  const text=await optional(join(profile,"mcp.json"));
  if (text!==undefined) {
    if (resolve(getAgentDir())!==resolve(cwd) || resolve(profile)===resolve(cwd))
      throw Error("MCP requires a private session directory.");
    const config=JSON.parse(text);
    for (const entry of Object.values(config.mcpServers ?? {})) {
      if (!isAbsolute(entry.command ?? "") || entry.url!==undefined ||
          (entry.type!==undefined && entry.type!=="stdio") || entry.env || entry.auth || entry.headers)
        throw Error("Desktop MCP requires an absolute stdio executable without inline credentials.");
    }
    await writeFile(join(cwd,"mcp.json"),text,{flag:"wx",mode:0o600});
  }
  return createMcpExtension();
}

export async function loadResources({cwd,profile,settingsManager,skillRoot,skills,guidance,extensionFactories}) {
  const trust=await trustPolicy(profile);
  const factories=[...extensionFactories];
  if (trust.mcp===true) factories.push(await enableMcp(profile,cwd));
  // Never traverse ancestors of the transport directory for instructions.
  const context=[];
  if (profile) {
    for (const name of ["AGENTS.override.md","AGENTS.md","CLAUDE.md"]) {
      const path=join(profile,name);
      const content=await optional(path);
      if (content!==undefined) {
        context.push({path,content});
        break;
      }
    }
  }
  settingsManager.setProjectTrusted(false);
  const loader=new DefaultResourceLoader({
    cwd,agentDir:profile ?? cwd,settingsManager,packageCommandOutput:"capture",
    noExtensions:trust.extensions!==true,noContextFiles:true,noThemes:true,
    noSkills:!profile,noPromptTemplates:!profile,
    agentsFilesOverride:()=>({agentsFiles:context}),
    additionalSkillPaths:[skillRoot],
    appendSystemPromptOverride:base=>[...base,...guidance],
    extensionFactories:factories,
  });
  await loader.reload();
  if (loader.getExtensions().errors.length) throw Error("Pi extension loading failed.");
  for (const skill of loader.getSkills().skills) skills.add(resolve(skill.filePath));
  return loader;
}
