import { createServer, type ServerResponse } from "node:http";
import { readFile, stat } from "node:fs/promises";
import { resolve, extname } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { once } from "node:events";
import { z } from "zod";
import { Workspace } from "./workspace.ts";
import { connectPi, type Emit } from "./pi.ts";
import { OfficeService, officeClient } from "./office.ts";

const dist=fileURLToPath(new URL("../web/dist/",import.meta.url));
const mime:Record<string,string>={".js":"text/javascript",".css":"text/css",".html":"text/html",".svg":"image/svg+xml",".woff2":"font/woff2"};
const request=z.strictObject({op:z.string(),args:z.record(z.string(),z.unknown()).default({})});
const piOps=new Set(["state","new_session","switch_session","prompt","abort","compact","fork","set_model"]);

export async function start(cwd:string,port=0) {
  if (!(await stat(cwd)).isDirectory()) throw new Error("请指定可信分析目录");
  const client=officeClient();
  const workspace=new Workspace(cwd);
  const streams=new Set<ServerResponse>();
  const emit:Emit = e=>{
    const data="data: "+JSON.stringify(e)+"\n\n";
    for (const stream of streams) if (!stream.write(data) && stream.writableLength>4e6) stream.destroy();
  };
  const pi=await connectPi(workspace,emit);
  const office=new OfficeService(workspace,pi,client);
  const server=createServer(async (req,res)=>{
    const {url,method,headers}=req;
    res.setHeader("Cache-Control","no-store");
    res.setHeader("X-Content-Type-Options","nosniff");
    res.setHeader("Content-Security-Policy","default-src 'self'; connect-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'");
    if (headers.host!==host || (headers.origin && headers.origin!==origin) ||
        (headers["sec-fetch-site"] && !["same-origin","none"].includes(headers["sec-fetch-site"]))) {
      res.writeHead(403).end(); return;
    }
    if (url==="/events" && method==="GET") {
      res.writeHead(200,{"Content-Type":"text/event-stream"});
      streams.add(res);
      res.write('data: {"type":"refresh"}\n\n');
      const keep=setInterval(()=>res.write(":\n\n"),20000);
      res.on("close",()=>{ streams.delete(res);clearInterval(keep); });
      return;
    }
    if (url==="/api" && method==="POST" && headers["x-dbfox"]==="1" && headers.origin===origin) {
      res.setHeader("Content-Type","application/json; charset=utf-8");
      let privateError=false;
      try {
        let body="";
        req.setEncoding("utf8");
        for await (const part of req) {
          body+=part;
          if (body.length>2000000) throw new Error("请求过大");
        }
        const {op,args}=request.parse(JSON.parse(body));
        privateError=piOps.has(op);
        const value=privateError?await pi.run(op,args):op.startsWith("office_")?await office.run(op,args):await workspace.run(op,args);
        res.end(JSON.stringify({ok:true,value}));
      } catch (error) {
        const message=error instanceof z.ZodError ? error.issues.map(i=>i.path.join(".")+" "+i.message).join("\n")
          : privateError ? "Pi 无法执行此操作，请检查当前会话状态与模型配置" :
            error instanceof Error?error.message:"请求失败";
        res.end(JSON.stringify({ok:false,error:message.slice(0,2000)}));
      }
      return;
    }
    if (method==="GET" && url && (url==="/" || /^\/assets\/[\w.-]+$/.test(url))) {
      const path=resolve(dist,url==="/"?"index.html":url.slice(1));
      try {
        const body=await readFile(path);
        res.writeHead(200,{"Content-Type":mime[extname(path)]??"application/octet-stream"}).end(body);
        return;
      } catch { /* file not in build */ }
    }
    res.writeHead(404).end();
  });
  server.listen(port,"127.0.0.1");
  await once(server,"listening");
  const address=server.address();
  if (!address || typeof address==="string") throw new Error("工作空间未成功启动");
  const host="127.0.0.1:"+address.port;
  const origin="http://"+host;
  return {origin,async close(){
    server.close();
    server.closeAllConnections();
    office.close();
    await pi.runtime.session.abort();
    await pi.runtime.dispose();
    workspace.close();
  }};
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href===import.meta.url) {
  if (!process.argv[2]) throw new Error("请指定可信工作目录，例如 npm start -- D:/Analysis");
  await stat(resolve(dist,"index.html")).catch(()=>{throw new Error("请先运行 npm run build")});
  const app=await start(resolve(process.env.INIT_CWD??process.cwd(),process.argv[2]),Number(process.argv[3]??0));
  console.log("DBFox · "+app.origin+"\n仅用于可信工作目录。Pi、Shell 和 Python 以当前用户权限执行。");
  process.once("SIGINT",()=>void app.close());
  process.once("SIGTERM",()=>void app.close());
}
