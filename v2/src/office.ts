import { randomUUID } from "node:crypto";
import { writeFile } from "node:fs/promises";
import { join } from "node:path";
import { Cron } from "croner";
import { Client, EventDispatcher, WSClient } from "@larksuiteoapi/node-sdk";
import { z } from "zod";
import type { PiHost } from "./pi.ts";
import { draft, type Workspace } from "./workspace.ts";

const binding = z.object({
  tenant:z.string().trim().min(1), sender:z.string().regex(/^ou_[\w-]+$/), chat:draft.shape.chat_id,
});
type Connection = {
  api: Client;
  listener?: {scope:z.infer<typeof binding>, socket:WSClient};
};
// SDK errors can include HTTP request headers. Surface operation status only.
const logger={error(){},warn(){},info(){},debug(){},trace(){}};

export function officeClient():Connection|undefined {
  const {FEISHU_APP_ID:appId, FEISHU_APP_SECRET:appSecret, FEISHU_TENANT_KEY:tenant,
    FEISHU_SENDER_ID:sender, FEISHU_CHAT_ID:chat} = process.env;
  delete process.env.FEISHU_APP_SECRET;
  if (!appId || !appSecret) return;
  const options={appId,appSecret,logger};
  const api=new Client(options);
  if (!tenant && !sender && !chat) return {api};
  const parsed=binding.safeParse({tenant,sender,chat});
  if (!parsed.success) throw new Error("飞书收件箱需要同时配置租户、私聊和发送者。");
  return {api,listener:{scope:parsed.data,socket:new WSClient(options)}};
}

const task=z.object({id:z.string().uuid(),cron:z.string().trim().max(120).regex(/^([0-9*,/-]+ +){4}[0-9*,/-]+$/),
  prompt:z.string().trim().min(1).max(8000),session:z.string(),model:z.string(),chat_id:draft.shape.chat_id.nullish()});
const identity=z.object({id:z.string().uuid()});
const messageId=z.string().regex(/^om_[\w-]+$/);
const textBody=z.object({text:z.string().trim().min(1).max(8000)});
function messageText(content?:string) {
  try {return textBody.parse(JSON.parse(content??"")).text;}
  catch {return undefined;}
}

async function remote<T>(fn:()=>Promise<T>) {
  try {return await fn();} catch {throw new Error("飞书请求未确认，请检查权限和网络。发送状态请在飞书核对。");}
}

export class OfficeService {
  w:Workspace;
  pi:PiHost;
  client?:Connection;
  timers=new Map<string,Cron>();
  private scope?:string;
  private closed=false;
  private failed=false;

  constructor(w:Workspace,pi:PiHost,client?:Connection) {
    this.w=w;
    this.pi=pi;
    this.client=client;
    const {db}=w;
    db.exec(`CREATE TABLE IF NOT EXISTS tasks(
      id TEXT PRIMARY KEY,cron TEXT,prompt TEXT,session TEXT,model TEXT,last TEXT,slot INTEGER,chat_id TEXT);
      CREATE TABLE IF NOT EXISTS office_runs(
        task_id TEXT,slot INTEGER,status TEXT,PRIMARY KEY(task_id,slot));
      CREATE TABLE IF NOT EXISTS office_inbox(
        scope TEXT,message_id TEXT,text TEXT,received TEXT,PRIMARY KEY(scope,message_id));
      CREATE TABLE IF NOT EXISTS office_replies(
        draft_id TEXT PRIMARY KEY REFERENCES drafts(id) ON DELETE CASCADE,scope TEXT,message_id TEXT);`);
    if (!db.prepare("PRAGMA table_info(tasks)").all().some(c=>c.name==="chat_id"))
      db.exec("ALTER TABLE tasks ADD COLUMN chat_id TEXT");
    for (const row of db.prepare("SELECT * FROM tasks").all()) this.install(task.parse(row));
    if (client?.listener) {
      const {scope,socket}=client.listener;
      const key=JSON.stringify([client.api.appId,scope.tenant,scope.sender,scope.chat]);
      this.scope=key;
      const eventDispatcher=new EventDispatcher({logger}).register({
        "im.message.receive_v1":async event=>{
          const {message:m,sender:s}=event;
          if (this.closed || event.app_id!==client.api.appId || event.tenant_key!==scope.tenant ||
              s?.tenant_key!==scope.tenant || s.sender_type!=="user" || s.sender_id?.open_id!==scope.sender ||
              m?.chat_type!=="p2p" || m.chat_id!==scope.chat || m.message_type!=="text" ||
              !messageId.safeParse(m.message_id).success) return;
          const text=messageText(m.content);
          if (!text) return;
          db.prepare("INSERT OR IGNORE INTO office_inbox VALUES(?,?,?,?)")
            .run(key,m.message_id,text,new Date().toISOString());
        },
      });
      void socket.start({eventDispatcher}).catch(()=>{this.failed=true;});
    }
  }

  private install(t:z.infer<typeof task>) {
    let timer:Cron;
    try {
      timer=new Cron(t.cron,{protect:true,catch:true},async()=>{
        const {db}=this.w;
        const slot=Math.floor(Date.now()/60000);
        const claimed=db.prepare("UPDATE tasks SET slot=?,last='执行中' WHERE id=? AND slot<?").run(slot,t.id,slot);
        if (!claimed.changes) return;
        db.prepare("INSERT INTO office_runs VALUES(?,?,'执行中')").run(t.id,slot);
        const session=this.pi.runtime.session;
        let status="已跳过，原会话或模型未就绪";
        if (session.sessionId===t.session && session.model && session.model.provider+"/"+session.model.id===t.model) {
          if (this.pi.busy) status="已跳过，会话正忙";
          else try {
            const before=session.messages.at(-1);
            await this.pi.ask(t.prompt);
            if (this.closed) return;
            const end=session.messages.at(-1);
            if (end!==before && end?.role==="assistant" && end.stopReason==="stop") {
              status="已完成";
              if (t.chat_id && db.prepare("SELECT id FROM tasks WHERE id=?").get(t.id)) {
                const text=end.content.map(c=>c.type==="text"?c.text:"").join("").trim();
                if (!draft.shape.text.safeParse(text).success) status="已完成，请在对话中整理草稿";
                else {
                  await this.w.run("draft_message",{chat_id:t.chat_id,text});
                  status="已生成待审草稿";
                }
              }
            } else status="未完成";
          } catch {status="执行失败";}
        }
        if (this.closed) return;
        db.prepare("UPDATE office_runs SET status=? WHERE task_id=? AND slot=?").run(status,t.id,slot);
        db.prepare("UPDATE tasks SET last=? WHERE id=? AND slot=?").run(status,t.id,slot);
      });
    } catch {throw new Error("Cron 表达式无效，请按分、时、日、月、星期填写");}
    if (!timer.nextRun()) {
      timer.stop();
      throw new Error("定时任务没有下一次运行时间");
    }
    this.timers.set(t.id,timer);
  }

  close() {
    this.closed=true;
    for (const timer of this.timers.values()) timer.stop();
    this.timers.clear();
    this.client?.listener?.socket.close({force:true});
  }

  async run(op:string,args:object) {
    const {db}=this.w;
    const client=this.client?.api;
    const listener=this.client?.listener;
    if (op==="office_state") return {
      ready:!!client,
      listener:listener && {chat_id:listener.scope.chat,sender:listener.scope.sender,
        status:this.failed?"failed":listener.socket.getConnectionStatus().state},
      inbox:db.prepare("SELECT message_id,text,received FROM office_inbox WHERE scope=? AND text IS NOT NULL ORDER BY rowid DESC LIMIT 50")
        .all(this.scope??null),
      tasks:db.prepare("SELECT * FROM tasks").all().map(t=>({...t,next:this.timers.get(String(t.id))?.nextRun()})),
      runs:db.prepare("SELECT r.*,t.cron FROM office_runs r LEFT JOIN tasks t ON t.id=r.task_id ORDER BY r.rowid DESC LIMIT 30").all(),
      drafts:db.prepare(`SELECT d.*,r.message_id AS reply_to FROM drafts d LEFT JOIN office_replies r ON r.draft_id=d.id
        ORDER BY d.status='draft' DESC,d.rowid DESC LIMIT 100`).all(),
    };
    if (op==="office_schedule") {
      const session=this.pi.runtime.session;
      const model=session.model;
      if (this.pi.busy || !model || model.provider==="unknown" || !session.messages.some(m=>m.role==="assistant" && m.stopReason==="stop"))
        throw new Error("请先在当前会话与 Pi 完成对话");
      const t=task.parse({...args,id:randomUUID(),session:session.sessionId,model:model.provider+"/"+model.id});
      this.install(t);
      try {
        db.prepare("INSERT INTO tasks VALUES(?,?,?,?,?,'等待运行',0,?)").run(t.id,t.cron,t.prompt,t.session,t.model,t.chat_id??null);
      } catch (e) {
        this.timers.get(t.id)?.stop();
        this.timers.delete(t.id);
        throw e;
      }
      return t.id;
    }
    if (op==="office_cancel") {
      const {id}=identity.parse(args);
      db.prepare("DELETE FROM tasks WHERE id=?").run(id);
      this.timers.get(id)?.stop();
      this.timers.delete(id);
      return true;
    }
    if (op==="office_discard") {
      db.prepare("DELETE FROM drafts WHERE id=? AND status='draft'").run(identity.parse(args).id);
      return true;
    }
    if (!client) throw new Error("当前未连接飞书机器人");
    if (op==="office_archive" || op==="office_reply") {
      const {message_id}=z.object({message_id:messageId}).parse(args);
      if (!listener || !this.scope) throw new Error("未绑定收件箱");
      if (op==="office_archive") {
        db.prepare("UPDATE office_inbox SET text=NULL WHERE scope=? AND message_id=?").run(this.scope,message_id);
        return true;
      }
      const {text}=z.object({text:draft.shape.text}).parse(args);
      if (!db.prepare("SELECT 1 FROM office_inbox WHERE scope=? AND message_id=? AND text IS NOT NULL").get(this.scope,message_id))
        throw new Error("原消息已不在当前收件箱");
      const id=randomUUID();
      db.exec("BEGIN IMMEDIATE");
      try {
        db.prepare("INSERT INTO drafts VALUES(?,?,?,?,'draft')").run(id,listener.scope.chat,text,new Date().toISOString());
        db.prepare("INSERT INTO office_replies VALUES(?,?,?)").run(id,this.scope,message_id);
        db.exec("COMMIT");
      } catch (e) {db.exec("ROLLBACK");throw e;}
      return id;
    }
    if (op==="office_send") {
      const {id,reply_to}=identity.extend({reply_to:messageId.nullish()}).parse(args);
      const {chat_id,text}=draft.strip().parse(args);
      const claim=db.prepare(`UPDATE drafts SET status='unknown' WHERE id=? AND chat_id=? AND text=? AND status='draft'
        AND ((? IS NULL AND NOT EXISTS (SELECT 1 FROM office_replies WHERE draft_id=drafts.id)) OR
          EXISTS (SELECT 1 FROM office_replies WHERE draft_id=drafts.id AND scope=? AND message_id=?))`)
        .run(id,chat_id,text,reply_to??null,this.scope??null,reply_to??null);
      if (!claim.changes) throw new Error("草稿状态或收件箱绑定已改变，请重新核对");
      await remote(async()=>{
        const data={msg_type:"text",content:JSON.stringify({text}),uuid:id};
        const response=reply_to ? await client.im.message.reply({path:{message_id:reply_to},data})
          : await client.im.message.create({params:{receive_id_type:"chat_id"},data:{...data,receive_id:chat_id}});
        if (response.code!==0 || !response.data?.message_id) throw new Error();
      });
      db.prepare("UPDATE drafts SET status='sent' WHERE id=?").run(id);
      return true;
    }
    if (op==="office_inbox") {
      const chat=draft.shape.chat_id.parse((args as {chat_id?:unknown}).chat_id);
      return remote(async()=>{
        const response=await client.im.message.list({params:{container_id_type:"chat",container_id:chat,sort_type:"ByCreateTimeDesc",page_size:20}});
        if (response.code!==0) throw new Error();
        return (response.data?.items??[]).filter(m=>m.msg_type==="text" && !m.deleted)
          .map(m=>messageText(m.body?.content)).filter(Boolean);
      });
    }
    if (op==="office_import") {
      const {doc,range}=z.object({doc:z.string().regex(/^[a-zA-Z0-9_-]+$/),
        range:z.string().regex(/^([a-zA-Z0-9_-]+![A-Z]+[1-9]\d*:[A-Z]+[1-9]\d*)?$/)}).parse(args);
      if (!range) return remote(async()=>{
        const response=await client.docx.document.rawContent({path:{document_id:doc}});
        if (response.code!==0 || !response.data?.content) throw new Error();
        return response.data.content;
      });
      const [header,...rows]=await remote(async()=>{
        const response=await client.request({method:"GET",url:"/open-apis/sheets/v2/spreadsheets/"+doc+"/values/"+range});
        if (response.code!==0) throw new Error();
        const cell=z.union([z.string(),z.boolean(),z.number().refine(n=>!Number.isInteger(n)||Number.isSafeInteger(n)),z.null()]);
        return z.array(z.array(cell)).min(2).parse(response.data.valueRange.values);
      });
      const keys=header.map(v=>String(v??"").trim());
      if (!keys.length || keys.includes("") || new Set(keys.map(k=>k.toLowerCase())).size!==keys.length || rows.some(r=>r.length>keys.length))
        throw new Error("请检查首行字段名和所选范围");
      const path="sheet_"+randomUUID().replaceAll("-","")+".jsonl";
      await writeFile(join(this.w.cwd,path),rows.map(row=>JSON.stringify(Object.fromEntries(keys.map((k,i)=>[k,row[i]??null])))).join("\n"),{flag:"wx"});
      await this.w.run("source_add",{path});
      this.pi.emit({type:"refresh"});
      return "已接入飞书表格快照 "+path+"，范围 "+range+"。";
    }
    throw new Error("未知协作操作");
  }
}
