import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import { existsSync } from "node:fs";
import { readdir } from "node:fs/promises";
import { join, resolve } from "node:path";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../", import.meta.url));
const venv = resolve(root, "..", ".venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python");
const python = process.env.DBFOX_PYTHON || (existsSync(venv) ? venv : "python");
export const dataOps = new Set(["source_add","source_remove","catalog","schema_inspect","schema_search",
  "knowledge_set","column_profile","sql_validate","sql_execute_readonly","python_run","results","result_page",
  "result_refresh","result_export"]);

export async function files(cwd: string) {
  const names: string[] = [];
  async function visit(dir: string) {
    for (const item of await readdir(join(cwd,dir), {withFileTypes:true})) {
      if (names.length >= 2000) break;
      if (item.name.startsWith(".") || item.name === "node_modules" || item.isSymbolicLink()) continue;
      const path = dir + item.name;
      if (item.isDirectory()) await visit(path + "/");
      else if (/\.(sqlite3?|db|duckdb|csv|tsv|parquet|xlsx|jsonl?)$/i.test(path)) names.push(path);
    }
  }
  await visit("");
  return names;
}

// A single Python process reuses the catalog across interactive reads. Never replay a failed call.
export class Data {
  cwd: string;
  private child?: ChildProcessWithoutNullStreams;
  private queue = Promise.resolve();
  private pending?: {resolve:(result:unknown)=>void, reject:(reason:Error)=>void};

  constructor(cwd: string) { this.cwd = cwd; }

  private start() {
    const child = spawn(python, ["-u", "-X", "utf8", join(root,"data","worker.py")], {
      cwd:this.cwd, windowsHide:true, detached:process.platform !== "win32",
    });
    this.child = child;
    child.stderr.resume();
    const failed = () => {
      if (this.child === child) this.close(new Error("数据进程未正常返回。请检查 .venv 和 v2/data 依赖。"));
    };
    child.on("error",failed).on("close",failed);
    child.stdin.on("error",failed);
    createInterface({input:child.stdout}).on("line", line => {
      if (this.child !== child || !this.pending) return;
      try {
        const response = JSON.parse(line);
        if (response.ok) this.pending.resolve(response.value);
        else this.pending.reject(new Error(response.error));
        this.pending = undefined;
      } catch { failed(); }
    });
    return child;
  }

  call<T = unknown>(op:string,args:object = {},signal?:AbortSignal):Promise<T> {
    const task = this.queue.then(async () => {
      signal?.throwIfAborted();
      const child = this.child ?? this.start();
      const cancel = () => this.close(new Error("操作已取消，请检查已写入的结果。"));
      signal?.addEventListener("abort",cancel,{once:true});
      try {
        return await new Promise<unknown>((resolve,reject) => {
          this.pending = {resolve,reject};
          child.stdin.write(JSON.stringify({op,args}) + "\n");
        });
      } finally { signal?.removeEventListener("abort",cancel); }
    });
    this.queue = task.then(()=>{},()=>{});
    return task as Promise<T>;
  }

  close(error = new Error("数据进程已关闭")) {
    const child = this.child;
    this.child = undefined;
    this.pending?.reject(error);
    this.pending = undefined;
    if (!child?.pid || child.exitCode !== null || child.signalCode !== null) return;
    if (process.platform === "win32") {
      spawn("taskkill",["/pid",String(child.pid),"/t","/f"],{windowsHide:true,stdio:"ignore"})
        .on("error",()=>child.kill());
    } else {
      try { process.kill(-child.pid,"SIGKILL"); } catch { child.kill(); }
    }
  }
}
