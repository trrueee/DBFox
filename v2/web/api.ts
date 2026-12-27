import type { DataPage } from "../src/types";
import type { SurfaceSpec } from "../src/surfaces";

export type Source = {source_id:string, path:string, tables:{table:string, columns:DataPage["columns"]}[]};
export type Match = {source_id:string, table:string, column:string, score:number, reasons:string[]};
export type Analysis = Pick<DataPage,"id"|"total"|"columns"> & {
  created_at:string, kind:"sql"|"python", code:string, sources:string[], inputs:string[], path:string,
  refreshed_from?:string, tables?:string[], revisions?:Record<string,string>
};
export type AppRef = {app_id:string, version:number};
export type AppInfo = AppRef & {title:string, created_at:string};
export type Application = AppRef & {spec:SurfaceSpec, pages:DataPage[]};
export type Message = {role:"user"|"assistant"|"tool", text:string, name?:string, isError?:boolean} & Partial<AppRef>;
export type State = {
  cwd:string, sessionId:string, model:string, models:string[], busy:boolean,
  messages:Message[], skills:string[], sessions:{id:string,title:string}[], tools:string[]
};
export type Report = (error:unknown) => void;
export type Ask = (text:string) => void;

export async function api<T>(op:string, args:object = {}):Promise<T> {
  const response = await fetch("/api", {
    method:"POST", headers:{"Content-Type":"application/json","X-DBFox":"1"},
    body: JSON.stringify({op,args}),
  });
  const body = await response.json();
  if (!response.ok || !body.ok) throw new Error(body.error || "请求失败，请确认工作空间服务正在运行。");
  return body.value;
}

export const shortId = (id:string) => id.replace(/^result_/, "").slice(0,8);
export const quote = (name:string) => '"' + name.replaceAll('"','""') + '"';
export const sqlName = (source:string, table:string) => quote(source) + "." + quote(table);

export function downloadJson(name:string, value:unknown) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(value,null,2)],{type:"application/json"}));
  const a = document.createElement("a");
  a.href = url;
  a.download = name + ".json";
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
