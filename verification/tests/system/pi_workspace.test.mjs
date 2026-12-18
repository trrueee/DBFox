import test from "node:test";
import assert from "node:assert/strict";
import {mkdtemp, readFile, rm, writeFile} from "node:fs/promises";
import {join} from "node:path";
import {tmpdir} from "node:os";
import {workspaceTools} from "../../../engine/pi_host/workspace.mjs";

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
