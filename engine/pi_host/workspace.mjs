import {
  createBashToolDefinition, createEditToolDefinition, createFindToolDefinition,
  createGrepToolDefinition, createLsToolDefinition, createPowerShellToolDefinition,
  createReadToolDefinition, createWriteToolDefinition,
} from "@earendil-works/pi-coding-agent";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { constants, existsSync } from "node:fs";
import { copyFile, mkdir } from "node:fs/promises";
import { basename, join } from "node:path";
import { rgPath } from "@vscode/ripgrep";
import { Minimatch } from "minimatch";

// Pi resolves grep in its private bin. Never search the project or the
// signed-in user's PATH for an executable, or download one during a request.
export async function prepareProjectSearch(cwd) {
  const bin=join(cwd,"bin");
  const rg=join(bin,basename(rgPath));
  if (!existsSync(rg)) {
    await mkdir(bin,{recursive:true});
    await copyFile(rgPath,rg,constants.COPYFILE_EXCL);
  }
  // Preserve an explicitly installed Pi fd. Otherwise share grep's binary
  // through Pi's FindOperations instead of installing a second scanner.
  if (!existsSync(join(bin,process.platform==="win32"?"fd.exe":"fd"))) return rg;
}

function findOperations(rg,signal) {
  return {
    exists:existsSync,
    async glob(pattern,cwd,{ignore,limit}) {
      const glob=(process.platform==="win32" ? pattern.replaceAll("\\","/") : pattern).replace(/^(\.\/)+/,"");
      const matcher=new Minimatch(glob,{matchBase:true,dot:true,noext:true,nocomment:true,nonegate:true,
        nocase:glob===glob.toLowerCase()});
      // A positive rg --glob overrides .gitignore. Match only the filenames
      // from rg's ignore-aware walk. The pattern is never a filesystem path.
      const args=["--files","--null","--no-config","--hidden","--no-ignore-parent","--no-require-git",
        "--path-separator","/",...ignore.flatMap(p=>["--glob","!"+p])];
      const child=spawn(rg,args,{cwd,signal,windowsHide:true,stdio:["ignore","pipe","ignore"]});
      const found=[];
      let tail="";
      child.stdout.setEncoding("utf8").on("data",chunk=>{
        const names=(tail+chunk).split("\0");
        tail=names.pop();
        for (const name of names) {
          if (found.length>=limit) break;
          if (matcher.match(name)) found.push(name);
          if (found.length===limit) child.kill();
        }
      });
      const [code]=await once(child,"close");
      if (found.length<limit && code!==0 && code!==1) throw Error("Could not finish searching the project.");
      return found;
    },
  };
}

// Pi owns the tools, their local backends and cancellation. The desktop only
// supplies the current project grant, a clean child environment and confirmation UI.
export function workspaceTools({cwd,project,skills,projectPath,shellEnv,confirm,data,search,table,previewInputs}) {
  const shell = process.platform==="win32" ? createPowerShellToolDefinition : createBashToolDefinition;
  // The native Windows shell sets console encoding only. Keep file writes and
  // piped text in UTF-8 as well, without overriding explicit -Encoding options.
  const commandPrefix = process.platform==="win32"
    ? "$OutputEncoding = [Console]::OutputEncoding; $PSDefaultParameterValues['Set-Content:Encoding']='utf8'; $PSDefaultParameterValues['Out-File:Encoding']='utf8'"
    : undefined;
  const tools=[];
  const factories=[createReadToolDefinition];
  if (project) factories.push(createLsToolDefinition,createFindToolDefinition,createGrepToolDefinition,
    createWriteToolDefinition,createEditToolDefinition,shell);
  for (const factory of factories) {
    const reading=factory===createReadToolDefinition;
    const writing=factory===createWriteToolDefinition || factory===createEditToolDefinition;
    const command=factory===shell;
    const tool=factory(cwd,command ? {
      exposeSessionEnvironment:false, commandPrefix,
      spawnHook:spawn=>({...spawn,env:{...shellEnv}}),
    } : undefined);
    const parameters={...tool.parameters,properties:{...tool.parameters.properties}};
    if (command && data) {
      parameters.properties.data_sources={type:"array",items:{type:"string",minLength:1},uniqueItems:true,
        description:"Grant this command read access via dbfox to the specified database or prepared dataset IDs. Omit or use [] for ordinary commands."};
    }
    if (reading && project && table) {
      parameters.properties.sheet={type:"string",
        description:"Select an exact XLSX sheet name. Omit to preview visible sheets. For XLSX, CSV, TSV, Parquet and Arrow, offset and limit refer to rows, including headers."};
    }
    tools.push({...tool,parameters,async execute(id,input,signal,update,ctx) {
      signal?.throwIfAborted();
      const args=structuredClone(input);
      if (reading && skills.has(args.path)) return tool.execute(id,args,signal,update,ctx);
      const path=command ? "." : args.path || ".";
      if (!project || /^(?:@?(?:[\\/~]|[A-Za-z]:))/.test(path) || path.includes(":"))
        throw Error("Use an authorized project-relative path.");
      const grant=await projectPath(tool.name,path);
      if (reading && (/\.(xlsx|parquet|arrow|ipc)$/i.test(grant.target)
          || (table && /\.(csv|tsv)$/i.test(grant.target)))) {
        if (!table) throw Error("Project table previews are unavailable. Use an approved project program.");
        const reply=await table(id,args);
        signal?.throwIfAborted();
        return {content:[{type:"text",text:reply.output}],structuredContent:reply.output,details:{},isError:reply.error};
      }
      if (reading && /\.(db|sqlite3?|duckdb)$/i.test(grant.target))
        throw Error("Binary database. Use the authorized database catalog and read-only queries.");
      if (reading && args.sheet!==undefined) throw Error("sheet requires an XLSX workbook.");
      const sources=command && data && args.data_sources;
      if (command) delete args.data_sources;
      if (sources?.length) {
        const reply=await data({type:"data_open",id,sources,command:args.command,
          root:grant.root,generation:grant.generation});
        if (!reply.env) throw Error(reply.error || "User denied data access. Do not retry.");
        try {
          signal?.throwIfAborted();
          const current=await projectPath(tool.name,path);
          if (JSON.stringify(current)!==JSON.stringify(grant)) throw Error("Project binding changed.");
          const authorized=factory(cwd,{exposeSessionEnvironment:false, commandPrefix,
            spawnHook:spawn=>({...spawn,env:{...shellEnv,...reply.env}})});
          // Do not echo the command-scoped credential into the Pi transcript
          // if a program prints its inherited environment during diagnostics.
          const token=reply.env.DBFOX_DATA_CHANNEL.split(":")[1];
          const clean=value=>JSON.parse(JSON.stringify(value).replaceAll(token,"[redacted]"));
          try {
            return clean(await authorized.execute(id,args,signal,update ? value=>update(clean(value)) : undefined,
              {...ctx,cwd:grant.root}));
          } catch (error) {
            if (error instanceof Error) error.message=error.message.replaceAll(token,"[redacted]");
            throw error;
          }
        } finally {
          await data({type:"data_close",id});
        }
      }
      if (command || writing) {
        const title=command ? "Pi · 本机命令（当前用户权限）" : "Pi · 修改项目文件";
        const detail=command ? args.command : JSON.stringify({...args,path:grant.target},null,2);
        if (!await confirm(title,grant.root+"\n\n"+detail))
          throw Error("User denied this operation. Do not retry.");
        const current=await projectPath(tool.name,path);
        if (JSON.stringify(current)!==JSON.stringify(grant))
          throw Error("Project or file changed during confirmation. The operation was not executed.");
      }
      signal?.throwIfAborted();
      if (!command) args.path=grant.target;
      const local=factory===createFindToolDefinition && search
        ? factory(cwd,{operations:findOperations(search,signal)}) : tool;
      const result=await local.execute(id,args,signal,update,{...ctx,cwd:grant.root});
      const sqlFile=data && previewInputs && (writing || reading) && /\.sql$/i.test(grant.target);
      if (writing && sqlFile && !result.isError) {
        // A successful write cannot be undone by a failed version lookup.
        const current=await projectPath("read",path).catch(()=>null);
        if (current?.target===grant.target && current.generation===grant.generation)
          notePreview(result,current,previewInputs);
      } else if (!command && !writing) {
        const current=await projectPath(tool.name,path);
        if (current.target!==grant.target || current.generation!==grant.generation)
          throw Error("Project binding changed during access.");
        if (sqlFile) notePreview(result,current,previewInputs);
      }
      return result;
    }});
  }
  return tools;
}

function notePreview(result,{sqlVersion,programMatch},inputs) {
  if (!sqlVersion) return;
  const status=programMatch
    ? "File bytes match SQL streamed by a project program this run. Check source, parameter values and results separately."
    : inputs.has(sqlVersion)
      ? "File bytes match a successful query_data input this run. Source, preview limits and interpretation still need checking."
      : "No exact SQL input match this run. Check the file itself with dbfox query SOURCE --sql-file PATH --format preview.";
  result.content.push({type:"text",text:status});
}
