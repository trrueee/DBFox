import { randomUUID } from "node:crypto";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { z } from "zod";
import { Data, dataOps, files } from "./data.ts";
import { sourceIds, surfaceSchema, validateBindings, type SurfaceSpec } from "./surfaces/index.ts";
import type { DataPage } from "./types.ts";

const app_id = z.string().uuid();
const version = z.int().positive();
export const publish = z.strictObject({ spec:surfaceSchema, app_id:app_id.optional(), base_version:version.optional() });
export const lookup = z.strictObject({ app_id, version:version.optional() });
export const draft = z.strictObject({chat_id:z.string().regex(/^oc_[a-zA-Z0-9_-]+$/),text:z.string().trim().min(1).max(5000)});

export class Workspace {
  data:Data;
  db:DatabaseSync;
  cwd:string;

  constructor(cwd:string) {
    this.cwd = cwd;
    this.data = new Data(cwd);
    mkdirSync(join(cwd,".dbfox"),{recursive:true});
    this.db = new DatabaseSync(join(cwd,".dbfox","workspace.sqlite"));
    this.db.exec(`
      PRAGMA busy_timeout=3000;
      CREATE TABLE IF NOT EXISTS apps(
        app_id TEXT, version INTEGER, title TEXT, spec TEXT, created_at TEXT,
        PRIMARY KEY(app_id,version)
      );
      CREATE TABLE IF NOT EXISTS drafts(
        id TEXT PRIMARY KEY, chat_id TEXT, text TEXT, created_at TEXT, status TEXT
      );`);
  }

  private async pages(spec:SurfaceSpec,signal?:AbortSignal) {
    const pages:DataPage[] = [];
    for (const id of sourceIds(spec)) {
      const page = await this.data.call<DataPage>("result_page",{id,limit:10000},signal);
      if (page.total > page.rows.length) throw new Error("交互应用每个来源最多 10,000 行。请先将完整数据聚合到分析粒度。");
      pages.push(page);
    }
    validateBindings(spec,pages);
    return pages;
  }

  async run(op:string,args:object,signal?:AbortSignal):Promise<unknown> {
    if (dataOps.has(op)) return this.data.call(op,args,signal);
    switch (op) {
      case "files": return files(this.cwd);
      case "apps": return this.db.prepare("SELECT app_id,version,title,created_at FROM apps ORDER BY rowid DESC").all();
      case "open_app": {
        const input = lookup.parse(args);
        const row = this.db.prepare("SELECT * FROM apps WHERE app_id=? AND (? IS NULL OR version=?) ORDER BY version DESC LIMIT 1")
          .get(input.app_id,input.version ?? null,input.version ?? null);
        if (!row) throw new Error("找不到此应用版本");
        const spec = surfaceSchema.parse(JSON.parse(String(row.spec)));
        return {...row,spec,pages:await this.pages(spec,signal)};
      }
      case "publish_app": {
        const input = publish.parse(args);
        if (!!input.app_id !== !!input.base_version) throw new Error("编辑应用需要 app_id 和 base_version");
        await this.pages(input.spec,signal);
        signal?.throwIfAborted();
        const id = input.app_id ?? randomUUID();
        const base = input.base_version ?? 0;
        const row = this.db.prepare(`INSERT INTO apps
          SELECT ?,?,?,?,? WHERE COALESCE((SELECT MAX(version) FROM apps WHERE app_id=?),0)=?
          RETURNING app_id,version,title,created_at`)
          .get(id,base+1,input.spec.title,JSON.stringify(input.spec),new Date().toISOString(),id,base);
        if (!row) throw new Error("应用版本已改变，请打开最新版本后再编辑");
        return row;
      }
      case "draft_message": {
        const {chat_id,text} = draft.parse(args);
        return this.db.prepare("INSERT INTO drafts VALUES(?,?,?,?,'draft') RETURNING id,status")
          .get(randomUUID(),chat_id,text,new Date().toISOString());
      }
      default: throw new Error("不支持的工作空间操作");
    }
  }

  close() {
    this.data.close();
    this.db.close();
  }
}
