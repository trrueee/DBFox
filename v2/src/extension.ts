import type { ExtensionAPI, ToolDefinition } from "@earendil-works/pi-coding-agent";
import { z } from "zod";
import { Workspace, draft, lookup, publish } from "./workspace.ts";

const name = z.string().trim().min(1);
const source_id = name.optional();
const limit = z.int().min(1).max(100).optional();
const id = z.string().regex(/^result_[a-f0-9]{32}$/);
const empty = z.strictObject({});
const tools: [string,string,z.ZodObject][] = [
  ["files","List candidate data files relative to this workspace.",empty],
  ["source_add","Index a workspace file or database. Use the same ID to refresh a changed source.",
    z.strictObject({path:name,source_id})],
  ["catalog","List registered sources and table names. Use schema_search for targeted discovery.",empty],
  ["schema_search","Find business terms and candidate columns with match reasons.",
    z.strictObject({query:name,source_id,limit})],
  ["schema_inspect","Inspect actual types, keys, relationships and confirmed business knowledge.",
    z.strictObject({source_id:name,table:name})],
  ["column_profile","Inspect a column's nulls, cardinality, range and most frequent values.",
    z.strictObject({source_id:name,table:name,column:name,limit:z.int().min(1).max(20).optional()})],
  ["sql_validate","Validate a read-only DuckDB query using source_id.table or result IDs. Returns an immutable validation_artifact_id.",
    z.strictObject({sql:name})],
  ["sql_execute_readonly","Execute an unchanged validated query. Returns immutable result id, row count and preview.",
    z.strictObject({validation_artifact_id:name})],
  ["python_run","Run local Python with host permissions. Use frames[result_id] for input DataFrames. Assign a DataFrame to result for SQL and app reuse.",
    z.strictObject({code:z.string().min(1),inputs:z.array(id).optional()})],
  ["results","List immutable results, their code and lineage. Use result_page for data.",empty],
  ["result_page","Read a page of an immutable result. Offset is zero-based.",
    z.strictObject({id,offset:z.int().nonnegative().optional(),limit})],
  ["apps","List saved interactive applications and versions.",empty],
  ["open_app","Read the specification of a saved app before editing it.",lookup],
  ["publish_app","Create or revise an interactive app from immutable result IDs (up to 10000 rows each). For revisions include app_id and base_version.",publish],
  ["draft_message","Prepare a Feishu message for human review in the workspace. Does not send it.",draft],
];

function preview(op:string, value:unknown) {
  if (op === "open_app") {
    const {pages,...app} = value as {pages:unknown[]};
    return app;
  }
  if (op === "catalog") return (value as {source_id:string,tables:{table:string}[]}[])
    .map(s=>({source_id:s.source_id,tables:s.tables.map(t=>t.table)}));
  if (op === "sql_execute_readonly" || op === "python_run") {
    const {id,total,columns,rows,stdout} = value as {id:string,total:number,columns:unknown[],rows:unknown[],stdout?:string};
    return {id,total,columns,rows:rows.slice(0,12),stdout:stdout?.slice(0,2000)};
  }
  return value;
}

export function register(pi:ExtensionAPI, getWorkspace:(cwd:string)=>Workspace) {
  for (const [name,description,schema] of tools) {
    const {$schema,...parameters} = z.toJSONSchema(schema,{target:"draft-7"});
    pi.registerTool({
      name,label:name,description,parameters:parameters as ToolDefinition["parameters"],
      async execute(_callId,params,signal,_onUpdate,ctx) {
        const input = schema.parse(params);
        const value = await getWorkspace(ctx.cwd).run(name,input,signal);
        const json = JSON.stringify(preview(name,value));
        const text = json.length <= 24000 ? json : json.slice(0,23900) + "\n[Preview truncated. Narrow the query or page.]";
        return {content:[{type:"text",text}],details:name === "publish_app" ? value : {}};
      },
    });
  }
}

export default function dbfox(pi:ExtensionAPI) {
  let workspace:Workspace|undefined;
  register(pi,cwd=> {
    if (workspace?.cwd !== cwd) {
      workspace?.close();
      workspace = new Workspace(cwd);
    }
    return workspace;
  });
  pi.on("session_shutdown",()=>{ workspace?.close(); workspace = undefined; });
}
