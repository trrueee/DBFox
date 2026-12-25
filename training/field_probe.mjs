// Load the real desktop resource loader and registry without a session or network request.
import {resolve} from "node:path";
import {sessionSettings, nativeRuntime, loginMethods} from "../engine/pi_host/models.mjs";
import {loadResources} from "../engine/pi_host/resources.mjs";
const [profile,cwd]=process.argv.slice(2);
const skills = new Set();
const loader = await loadResources({
  profile,cwd,skills,guidance:[],extensionFactories:[],
  skillRoot:resolve("dlcs/dbfox_data/backend/commerce/skills"),
  settingsManager:await sessionSettings(profile,true)
});
const extensions = loader.getExtensions().extensions;
if (extensions.length!==1) throw Error("Expected isolated observer");
const events = [...extensions[0].handlers.keys()];
for(const name of ["before_provider_request","message_end","session_start","after_provider_response","tool_execution_start","tool_execution_end"])
  if (!events.includes(name)) throw Error("Missing event handler "+name);
// Exercise only the observer's file path, without instantiating an agent or making a request.
const [start] = extensions[0].handlers.get("session_start");
await start({type:"session_start",reason:"startup"});
const runtime=await nativeRuntime();
const provider=runtime.getProvider("deepseek");
const model=runtime.getModel("deepseek","deepseek-flash");
if(!loginMethods(provider).includes("api_key") || model.baseUrl!=="https://api.deepseek.com")
  throw Error("Unexpected DeepSeek registry");
const {id,api,contextWindow,maxTokens,reasoning,baseUrl}=model;
console.log(JSON.stringify({events,skills:skills.size,id,api,contextWindow,maxTokens,reasoning,baseUrl}));
