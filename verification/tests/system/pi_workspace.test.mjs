import test from "node:test";
import assert from "node:assert/strict";
import {mkdir, mkdtemp, readFile, rm, writeFile} from "node:fs/promises";
import {join} from "node:path";
import {tmpdir} from "node:os";
import {prepareProjectSearch,workspaceTools} from "../../../engine/pi_host/workspace.mjs";

test("saved SQL distinguishes exact preview inputs from newly edited programs", async t=>{
  const root=await mkdtemp(join(tmpdir(),"pi-sql-"));
  t.after(()=>rm(root,{recursive:true,force:true}));
  const target=join(root,"report.sql");
  const previewInputs=new Set(["SELECT 1"]);
  let completed;
  const tools=workspaceTools({cwd:root,project:true,skills:new Set(),previewInputs,
    projectPath:async tool=>{
      const sqlVersion=tool==="read" ? await readFile(target,"utf8") : undefined;
      return {root,target,generation:1,sqlVersion,programMatch:completed===sqlVersion};
    },
    confirm:async()=>true,data:async()=>assert.fail("A file edit cannot authorize a query")});
  const run=async(name,args)=>(await tools.find(t=>t.name===name).execute("id",{path:"report.sql",...args})).content.at(-1).text;
  assert.match(await run("write",{content:"SELECT 1"}),/match a successful/);
  assert.match(await run("edit",{edits:[{oldText:"SELECT 1",newText:"SELECT 2"}]}),/No exact/);
  assert.match(await run("read",{}),/No exact/);
  completed="SELECT 2";
  assert.match(await run("read",{}),/streamed by a project program/);
  assert.match(await run("write",{content:"SELECT 3"}),/No exact/);
});

test("Pi finds project files and reads matching lines offline with its private search binary",async t=>{
  const cwd=await mkdtemp(join(tmpdir(),"pi-search-"));
  const root=join(cwd,"project");
  const old=process.env.PI_CODING_AGENT_DIR;
  process.env.PI_CODING_AGENT_DIR=cwd;
  t.after(async()=>{
    if (old) process.env.PI_CODING_AGENT_DIR=old;
    else delete process.env.PI_CODING_AGENT_DIR;
    await rm(cwd,{recursive:true,force:true});
  });
  for (const name of ["核算",".git","node_modules"]) await mkdir(join(root,name),{recursive:true});
  await writeFile(join(root,".gitignore"),"skip.md\n");
  await writeFile(join(root,"核算","政策.MD"),"monthly review\n");
  await writeFile(join(root,"核算","报表.csv"),"2025-07,100\n");
  for (const name of ["skip.md","node_modules/no.md",".git/no.md"]) await writeFile(join(root,name),"no");
  const tools=workspaceTools({cwd,project:true,skills:new Set(),search:await prepareProjectSearch(cwd),
    projectPath:async(_tool,path)=>({root,target:join(root,path),generation:"1"})});
  const run=async(name,input)=>(await tools.find(t=>t.name===name).execute("call",input)).content[0].text;
  assert.equal(await run("find",{pattern:"*.md"}),"核算/政策.MD");
  assert.equal(await run("find",{pattern:"核算/**/*.csv"}),"核算/报表.csv");
  assert.match(await run("find",{pattern:"*",limit:1}),/limit/i);
  assert.match(await run("grep",{pattern:"monthly"}),/政策.MD.*monthly review/);
  await assert.rejects(run("find",{pattern:"*",path:root}),/authorized/);
});

test("Pi edits the approved local file and refuses a changed grant", async t=>{
  const root=await mkdtemp(join(tmpdir(),"pi-edit-"));
  t.after(()=>rm(root,{recursive:true,force:true}));
  const target=join(root,"notes.txt");
  await writeFile(target,"alpha\r\nbeta\r\n");
  let generation=1;
  let allow=()=>true;
  const tools=workspaceTools({
    cwd:root,project:true,skills:new Set(),
    projectPath:async()=>({root,target,generation}),confirm:async()=>allow(),
  });
  const edit=tools.find(t=>t.name==="edit");
  const run=()=>edit.execute("call",{path:"notes.txt",edits:[{oldText:"alpha\nbeta",newText:"changed\nline"}]});
  allow=()=>false;
  await assert.rejects(run(),/denied/);
  allow=()=>{generation++;return true;};
  await assert.rejects(run(),/changed/);
  assert.equal(await readFile(target,"utf8"),"alpha\r\nbeta\r\n");
  allow=()=>true;
  await run();
  assert.equal(await readFile(target,"utf8"),"changed\r\nline\r\n");
});
