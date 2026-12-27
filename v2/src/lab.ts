// Explicit Pi extension for the offline comparison server in v2/local_model.py.
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { z } from "zod";

export default function lab(pi:ExtensionAPI) {
  const port=z.coerce.number().int().min(1).max(65535).parse(process.env.DBFOX_LAB_PORT);
  pi.registerProvider("dbfox-lab",{
    api:"openai-completions",baseUrl:"http://127.0.0.1:"+port+"/v1",apiKey:"offline",
    models:[{id:"qwen",name:"Qwen 本机实验模型",input:["text"],reasoning:false,
      contextWindow:32768,maxTokens:1024,cost:{input:0,output:0,cacheRead:0,cacheWrite:0}}],
  });
}
