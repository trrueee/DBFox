import {
  createBashToolDefinition, createEditToolDefinition, createFindToolDefinition,
  createGrepToolDefinition, createLsToolDefinition, createPowerShellToolDefinition,
  createReadToolDefinition, createWriteToolDefinition,
} from "@earendil-works/pi-coding-agent";

// Pi owns the tools, their local backends and cancellation. The desktop only
// supplies the current project grant, a clean child environment and confirmation UI.
export function workspaceTools({cwd,project,skills,projectPath,shellEnv,confirm}) {
  const shell = process.platform==="win32" ? createPowerShellToolDefinition : createBashToolDefinition;
  const tools=[];
  const factories=[createReadToolDefinition];
  if (project) factories.push(createLsToolDefinition,createFindToolDefinition,createGrepToolDefinition,
    createWriteToolDefinition,createEditToolDefinition,shell);
  for (const factory of factories) {
    const reading=factory===createReadToolDefinition;
    const writing=factory===createWriteToolDefinition || factory===createEditToolDefinition;
    const command=factory===shell;
    const tool=factory(cwd,command ? {
      exposeSessionEnvironment:false,
      spawnHook:spawn=>({...spawn,env:{...shellEnv}}),
    } : undefined);
    tools.push({...tool,async execute(id,input,signal,update,ctx) {
      signal?.throwIfAborted();
      const args=structuredClone(input);
      if (reading && skills.has(args.path)) return tool.execute(id,args,signal,update,ctx);
      const path=command ? "." : args.path || ".";
      if (!project || /^(?:@?(?:[\\/~]|[A-Za-z]:))/.test(path) || path.includes(":"))
        throw Error("Use an authorized project-relative path.");
      const grant=await projectPath(tool.name,path);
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
      const result=await tool.execute(id,args,signal,update,{...ctx,cwd:grant.root});
      if (!command && !writing) {
        const current=await projectPath(tool.name,path);
        if (current.target!==grant.target || current.generation!==grant.generation)
          throw Error("Project binding changed during access.");
      }
      return result;
    }});
  }
  return tools;
}
