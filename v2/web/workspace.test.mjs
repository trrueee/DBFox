import assert from "node:assert/strict";
import { test } from "node:test";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { chromium } from "playwright-core";
import { start } from "../src/server.ts";

// Run explicitly after the production build. No model or tenant required.
test("connect, inspect, edit, compute, visualize and reopen the saved application",async t=>{
  const root = await mkdtemp(join(import.meta.dirname,".dbfox-ui-"));
  process.env.PI_CODING_AGENT_DIR=join(root,".pi-test");
  let host, browser;
  t.after(async()=>{
    await browser?.close();
    await host?.close();
    await rm(root,{recursive:true,maxRetries:5});
  });
  const records = Array.from({length:130},(_,i)=>(i%2?"North":"East")+","+(i+1));
  await writeFile(join(root,"orders.csv"),["region,amount",...records].join("\n"));
  host = await start(root);
  browser = await chromium.launch(process.env.DBFOX_BROWSER_PATH ?
    {executablePath:process.env.DBFOX_BROWSER_PATH} : {channel:"chrome"});
  const page = await browser.newPage({viewport:{width:1360,height:820}});
  page.setDefaultTimeout(12_000);
  const errors=[];
  page.on("pageerror",error=>errors.push(error.message));
  page.on("console",m=>{if (m.type()==="error") errors.push([m.text(),m.location()]);});
  const button = name=>page.getByRole("button",{name,exact:true});
  const shot = name=>process.env.DBFOX_UI_SHOTS && page.screenshot({path:join(process.env.DBFOX_UI_SHOTS,name+".png")});
  try {
    await page.goto(host.origin);
    await page.locator(".crumb").getByText(/dbfox-ui-/).waitFor();
    await shot("empty");
    await button("添加数据源").click();
    await button("orders.csv").click();
    await button("接入并查看").click();
    await page.locator(".tree").first().click();
    await button("查看字段分布").click();
    await page.getByText(/130 行 · 0 个空值/).waitFor();
    await button("关闭").click();
    const code = page.locator(".cm-content");
    await code.click();
    await page.keyboard.press("ControlOrMeta+a");
    await page.keyboard.insertText('SELECT * FROM "orders"."data" ORDER BY amount');
    await page.keyboard.press("ControlOrMeta+Enter");
    await page.locator(".grid tbody tr").first().waitFor();
    await page.getByTitle("导出结果").click();
    await button("导出全部").click();
    await page.getByText(/已导出 130 行/).waitFor();
    await button("关闭").click();
    page.once("dialog",dialog=>dialog.accept());
    await page.getByTitle("重新加载来源并重算 SQL").click();
    await page.locator(".history").nth(1).waitFor();
    await button("下一页").click();
    await page.getByLabel("选中第 101 行").check();
    await button("追问 1 行").click();
    assert.match(await page.locator("#prompt").inputValue(),/第 101 行/);
    await page.locator(".result-bar").getByText("Python").click();
    await page.locator(".cm-content").getByText(/frames\[/).first().waitFor();
    await page.locator("nav .primary").click();
    await page.locator(".history").nth(2).waitFor();
    await shot("results");
    await button("创建应用").click();
    await page.locator(".chart canvas").waitFor();
    await page.getByLabel("region",{exact:true}).selectOption({label:"East"});
    await page.getByText("65",{exact:true}).first().waitFor();
    await button("保存新版本").click();
    await page.locator(".surface-actions").getByText("v2").waitFor();
    await shot("app");
    await page.reload();
    await page.locator(".nav button").filter({hasText:"v2"}).first().click();
    await page.locator(".chart canvas").waitFor();
    assert.equal(await page.locator(".metric strong").innerText(),"65");
    await button("追问").click();
    assert.match(await page.locator("#prompt").inputValue(),/selected/);
    const current = await page.evaluate(async()=>{
      const call=async(op,args)=> (await (await fetch("/api",{
        method:"POST",headers:{"X-DBFox":"1","Content-Type":"application/json"},
        body:JSON.stringify({op,args}),
      })).json()).value;
      const {app_id,version}=(await call("apps",{}))[0];
      return (await call("open_app",{app_id,version})).spec;
    });
    current.blocks.splice(2,1,{
      id:"graphic",type:"vega",span:2,title:"成交金额",fields:["region","amount"],source:current.blocks[0].source,
      grammar:JSON.stringify({
        width:220,height:140,
        encoding:{x:{field:"region",type:"nominal"},y:{field:"amount",type:"quantitative"}},
        layer:[
          {mark:"bar",encoding:{y:{field:"amount",aggregate:"mean",type:"quantitative"}}},
          {mark:"point",params:[{name:"window",select:"interval"}]},
        ],
      }),
    });
    await button("编辑定义").click();
    await code.click();
    await page.keyboard.press("ControlOrMeta+a");
    await page.keyboard.insertText(JSON.stringify(current));
    await button("保存新版本").click();
    await page.locator(".surface-actions").getByText("v3").waitFor();
    await page.locator(".vega canvas").waitFor();
    await page.setViewportSize({width:380,height:780});
    await page.locator(".chat").waitFor({state:"hidden"});
    assert.equal(await page.evaluate(()=>document.body.scrollWidth),380);
    await shot("mobile");
    assert.deepEqual(errors,[]);
  } catch(e) {
    await shot("error");
    t.diagnostic(JSON.stringify(errors));
    t.diagnostic(await page.locator("body").innerText());
    throw e;
  }
});
