// Run with the installed Electron binary. No sidecar, credentials or project required.
const { app, BrowserWindow, protocol } = require("electron");
const { readFileSync, mkdtempSync } = require("node:fs");
const { join } = require("node:path");
const { tmpdir } = require("node:os");
const assert = require("node:assert/strict");
const ts = require("typescript");

console.log("Starting isolated view check", process.versions.electron);
app.setPath("userData", mkdtempSync(join(tmpdir(), "dbfox-view-")));
const lib = {};
const code = ts.transpile(readFileSync(join(__dirname, "../main/appProtocol.ts"), "utf8"),
  { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 });
require("node:vm").compileFunction(code, ["require","exports"])(require, lib);
const guest = readFileSync(join(__dirname, "../src/features/generatedUi/guest.js"), "utf8");

protocol.registerSchemesAsPrivileged([
  {scheme:"dbfox-view", privileges:{standard:true, secure:true}},
  {scheme:"dbfox-app", privileges:{standard:true, secure:true, supportFetchAPI:true}},
]);

async function probe(bootstrap) {
  const frame = document.createElement("iframe");
  frame.sandbox = "allow-scripts";
  const channel = new MessageChannel();
  const input = n => ({state:{n},data:{rows:[{x:n}]},sources:{}});
  try {
    return await new Promise((resolve, reject) => {
      setTimeout(() => reject(Error("No frame response")), 8000);
      frame.onload = () => {
        frame.contentWindow.postMessage(bootstrap, "*", [channel.port2]);
        const body = `<script>
          let calls = 0;
          dbfox.onInput(({state, data}) => {
            calls++;
            if(state.n === 2) dbfox.setState({calls, x:data.rows[0].x, origin:self.origin,
              node:typeof require, desktop:typeof window.dbfoxDesktop});
          });
        </script>`;
        channel.port1.postMessage({type:"start", input:input(1), tokens:{}, libraries:[], body});
      };
      channel.port1.onmessage = ({data}) => {
        if (data.type === "ready") channel.port1.postMessage({type:"input",input:input(2)});
        if (data.type === "patch") resolve(JSON.parse(data.value));
        if (data.type === "error") reject(Error(data.value));
      };
      frame.src = "dbfox-view://frame/app";
      document.body.append(frame);
    });
  } finally {
    channel.port1.close();
    frame.remove();
  }
}

app.whenReady().then(async () => {
  const origin = "dbfox-app://localhost";
  protocol.handle("dbfox-app", () => new Response("<!doctype html><body></body>", {
    headers:{"Content-Type":"text/html", "Content-Security-Policy":lib.CONTENT_SECURITY_POLICY},
  }));
  protocol.handle("dbfox-view", request => lib.viewResponse(request, origin));
  const win = new BrowserWindow({show:false, webPreferences:{sandbox:true, nodeIntegration:false, contextIsolation:true}});
  await win.loadURL(origin+"/index.html");
  const result = await win.webContents.executeJavaScript(`(${probe})(${JSON.stringify(guest)})`);
  assert.deepEqual(result,{calls:2,x:2,origin:"null",node:"undefined",desktop:"undefined"});
  console.log("dbfox-view OK",result);
  app.exit(0);
}).catch(error => { console.error(error); app.exit(1); });
