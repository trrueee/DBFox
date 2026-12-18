// Private, single-operation JSON pipe. Never put credentials in arguments,
// diagnostics, environment variables, or the Pi profile.
import {createInterface} from "node:readline";
import {Console} from "node:console";
import {loginMethods,nativeRuntime} from "./models.mjs";

globalThis.console=new Console(process.stderr);
const input=createInterface({input:process.stdin});
const lines=input[Symbol.asyncIterator]();
const send=message=>process.stdout.write(JSON.stringify(message)+"\n");
const controller=new AbortController();
input.once("close",()=>controller.abort());
process.stdout.on("error",()=>process.exit(1));

async function receive() {
  const line=await lines.next();
  if (line.done) throw Error("Closed");
  return JSON.parse(line.value);
}

let sequence=0;
async function prompt({signal,...prompt}) {
  const id=++sequence;
  send({type:"prompt",id,prompt});
  signal?.throwIfAborted();
  const reply=await Promise.race([receive(),new Promise((_,reject)=>{
    signal?.addEventListener("abort",()=>reject(signal.reason),{once:true});
  })]);
  if (reply.id!==id || typeof reply.value!=="string" || reply.value.trimStart().startsWith("!"))
    throw Error("Invalid response");
  return reply.value;
}

try {
  const command=await receive();
  const runtime=await nativeRuntime();
  if (command.type==="catalog") {
    const providers=runtime.getProviders().map(provider=>({
      id:provider.id,name:provider.name,auth:loginMethods(provider),
      models:runtime.getModels(provider.id).map(({id,name,api,contextWindow,maxTokens,reasoning,input})=>
        ({id,name,api,contextWindow,maxTokens,reasoning,input})),
    })).filter(p=>p.auth.length && p.models.length);
    send({type:"catalog",providers});
  } else {
    const {provider,auth}=command;
    if (command.type!=="login" || !loginMethods(runtime.getProvider(provider)).includes(auth))
      throw Error("Unsupported login");
    const credential=await runtime.login(provider,auth,{
      signal:controller.signal,prompt,notify:event=>send({type:"notify",event}),
    });
    send({type:"credential",provider,credential});
  }
} catch {
  send({type:"error"});
  process.exitCode=1;
} finally {
  input.close();
  process.stdin.destroy();
}
