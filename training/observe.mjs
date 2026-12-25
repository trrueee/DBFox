// Installed only inside an isolated research profile. Never intercept headers.
import {appendFileSync} from "node:fs";
import {fileURLToPath} from "node:url";

const TRACE_FILE = fileURLToPath(new URL("../events.jsonl",import.meta.url));

function visible(value) {
  if (Array.isArray(value)) return value.filter(x => !["thinking","reasoning","redacted_thinking"].includes(x?.type)).map(visible);
  if (!value || typeof value !== "object") return value;
  if (["image","input_image","image_url","input_file","file"].includes(value.type)) return {type:"omitted_media"};
  return Object.fromEntries(Object.entries(value)
    .filter(([k]) => !["thinking","reasoning_content","reasoning","encrypted_content","signature","thinkingSignature","thoughtSignature","headers","apiKey","errorMessage","authorization","access_token","password"].includes(k))
    .map(([k,v])=>[k,visible(v)]));
}

export default function observe(pi) {

  const emit=(event, data)=>appendFileSync(TRACE_FILE,JSON.stringify({event,time:Date.now(),...visible(data)})+"\n",{mode:0o600});
  pi.on("session_start",()=>{emit("session",{});});
  pi.on("tool_execution_start",({toolCallId,toolName,parentToolCallId,args})=>{
    emit("execution_start",{toolCallId,toolName,parentToolCallId,args});
  });
  pi.on("tool_execution_end",({toolCallId,toolName,parentToolCallId,result,isError,durationMs})=>{
    emit("execution_end",{toolCallId,toolName,parentToolCallId,isError,durationMs,content:result?.content});
  });
  pi.on("before_provider_request", ({payload:p})=>{
    const {model,instructions,input,messages,tools,tool_choice,temperature,top_p,max_tokens,max_output_tokens}=p;
    emit("request",{model,instructions,input,messages,tools,tool_choice,temperature,top_p,max_tokens,max_output_tokens});
  });
  pi.on("message_end",({message:m})=>{
    const {role,content,model,api,provider,usage,stopReason,toolCallId,toolName,isError}=m;
    emit("message",{role,content,model,api,provider,usage,stopReason,toolCallId,toolName,isError});
  });
  pi.on("after_provider_response",({status})=>{emit("http",{status});});
}
