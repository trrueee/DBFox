// Pi owns tool schemas, text selection, edits, mutation queues and shell rendering.
// The SDK cwd is a virtual root. Only the workspace owner resolves real project paths.
import {isAbsolute, relative, resolve, sep} from "node:path";
import {readFile} from "node:fs/promises";
import {createHash, randomUUID} from "node:crypto";
import {
  createBashToolDefinition, createEditToolDefinition, createLsToolDefinition,
  createPowerShellToolDefinition, createReadToolDefinition, createWriteToolDefinition,
} from "@earendil-works/pi-coding-agent";

export function workspaceTools({cwd, catalog, active, skills, invoke}) {
  const workspace = new Map(catalog.filter(t=>t.owner==="dbfox.workspace").map(t=>[t.local,t.name]));
  const available = local => workspace.has(local) && active.includes(workspace.get(local));
  const versions = new Map();
  const tools = [];
  const projectPath = absolute => {
    const path = relative(cwd,absolute);
    if (isAbsolute(path) || path===".." || path.startsWith(".."+sep))
      throw Error("Use a project-relative path.");
    return path.split(sep).join("/");
  };
  // Operations close over one invocation, including concurrent Codemode calls.
  function bind(factory, description, operations) {
    const define = ops => factory(cwd,{operations:ops,exposeSessionEnvironment:false});
    tools.push({...define({}),description,
      async execute(id,args,signal,update,ctx) {
        const call = async (local,input,child=false) => {
          signal?.throwIfAborted();
          if (!available(local)) throw Error("No authorized project workspace for this operation.");
          const reply = await invoke(child ? randomUUID() : id,workspace.get(local),input);
          const observation = JSON.parse(reply.output);
          if (reply.error) throw Error(observation.error_message || observation.summary);
          return observation.facts;
        };
        return define(operations(call)).execute(id,args,signal,update,ctx);
      },
    });
  }
  async function readProject(call,absolute,editing=false) {
    const path = projectPath(absolute);
    let offset=0, sha, content="";
    // A continuation must belong to the exact same authorized file version.
    do {
      const page = await call("file_read",{path,offset},editing || offset!==0);
      if (typeof page.content!=="string" || !page.sha256 || (sha && page.sha256!==sha))
        throw Error("Project file changed or incomplete. Read again.");
      sha=page.sha256;
      content+=page.content;
      if (!page.content_truncated) break;
      if (!(page.next_offset>offset)) throw Error("Incomplete project file.");
      offset=page.next_offset;
    } while (true);
    const data=Buffer.from(content);
    if (createHash("sha256").update(data).digest("hex")!==sha)
      throw Error("Incomplete project file. Use file_read for an authorized excerpt.");
    if (!editing) versions.set(path,sha);
    return {sha,data};
  }
  bind(createReadToolDefinition,available("file_read") ?
    "Read authorized project text by relative path or an installed skill. Offset and limit count lines." :
    "Read an installed skill by its supplied path.",call=>({
      access:async absolute=>{if (!skills.has(absolute)) projectPath(absolute);},
      readFile:async absolute=>{
        if (skills.has(absolute)) return readFile(absolute);
        return (await readProject(call,absolute)).data;
      },
    }));
  function writer(call,expected) {
    return async (absolute,content)=>{
      const path=projectPath(absolute);
      const hash=expected ?? versions.get(path);
      await call("file_write",{path,content,...(hash ? {expected_sha256:hash} : {})});
      versions.delete(path);
    };
  }
  if (available("file_write")) {
    bind(createWriteToolDefinition,"Write project text with approval. Read before replacing an existing file.",
      call=>({mkdir:async dir=>{projectPath(dir);},writeFile:writer(call)}));
    if (available("file_read") && available("file_edit")) {
      bind(createEditToolDefinition,"Edit authorized project text with approval. Match all edits against the same file version.",
        call=>{
          let sha;
          return {
            access:async absolute=>{projectPath(absolute);},
            async readFile(absolute) {
              const file=await readProject(call,absolute,true);
              sha=file.sha;
              return file.data;
            },
            writeFile:(absolute,content)=>writer(call,sha)(absolute,content),
          };
        });
    }
  }
  if (available("file_search")) {
    bind(createLsToolDefinition,"List a project directory. Use file_search for recursive substring search.",call=>{
      const dirs=new Set();
      let entries;
      return {
        async exists(absolute) {
          const result=await call("file_search",{path_prefix:projectPath(absolute),query:""});
          dirs.add(absolute);
          for (const item of result.matches) if (item.is_dir) dirs.add(resolve(absolute,item.name));
          entries=result.matches.map(item=>item.name);
          if (result.truncated) entries.push("[partial listing — narrow with file_search]");
          return true;
        },
        stat:path=>({isDirectory:()=>dirs.has(path)}),
        readdir:()=>entries,
      };
    });
  }
  if (available("command_run")) {
    const windows=process.platform==="win32";
    bind(windows ? createPowerShellToolDefinition : createBashToolDefinition,
      "Run a command on the user's machine from the authorized project after approval. Use relative paths. Check the exit code. Output may be truncated.",
      call=>({
        async exec(command,_cwd,{onData,timeout}) {
          const argv=windows ? ["powershell.exe","-NoProfile","-NonInteractive","-Command",command] :
            ["bash","--noprofile","--norc","-c",command];
          const result=await call("command_run",{argv,...(timeout===undefined ? {} : {timeout_seconds:timeout})});
          onData(Buffer.from(result.output));
          if (result.truncated || result.observation_truncated) onData(Buffer.from("\n[partial output]"));
          if (result.timed_out) throw Error("Command timed out.");
          return {exitCode:result.exit_code};
        },
      }));
  }
  return tools;
}
