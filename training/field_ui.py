"""Inspect real generated documents using the local desktop Vite server and Chromium."""

import argparse
import os
import json
from pathlib import Path
import re
import subprocess

from playwright.sync_api import sync_playwright

from training.field_review import load
from training.field_check import fingerprint, require

ORIGIN = "http://127.0.0.1:5297"


def frame_response(kind):
    # Chromium lacks Electron's custom scheme. Serve the host's actual bootstrap
    # and CSP at a loopback URL. The sandbox and guest port remain unchanged.
    script = """
    const ts=require("typescript"),lib={};
    const code=ts.transpile(require("node:fs").readFileSync("main/appProtocol.ts","utf8"),
        {module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022});
    require("node:vm").compileFunction(code,["require","exports"])(require,lib);
    const r=lib.viewResponse(new Request("dbfox-view://frame/"+process.argv[1]),process.argv[2]);
    r.text().then(body=>console.log(JSON.stringify({headers:Object.fromEntries(r.headers),body})));
    """
    return json.loads(subprocess.check_output(["node", "-e", script, kind, ORIGIN], cwd="desktop"))


def inspect(outcome, output):
    answer = load(outcome)["answer"]
    blocks = re.findall(r"^```dbfox-(app|ui)\r?\n(.*?)^```", answer, re.M | re.S)
    require(len(blocks) == 1, "Expected one complete document")
    kind, raw = blocks[0]
    output.mkdir(exist_ok=False)
    report = {"source": fingerprint(outcome), "kind": kind, "states": []}
    with sync_playwright() as runtime:
        browser = runtime.chromium.launch(executable_path=os.getenv("FIELD_CHROMIUM"))
        page = browser.new_page(viewport={"width": 980, "height": 840}, service_workers="block")

        def route(req):
            if req.request.url == ORIGIN + "/verify":
                req.fulfill(
                    content_type="text/html", body='<meta charset="utf-8"><div id="root"></div>'
                )
            elif req.request.url in [ORIGIN + "/frame/app", ORIGIN + "/frame/vega"]:
                req.fulfill(**frame_response(req.request.url.split("/")[-1]))
            elif req.request.url.split("?")[0] == ORIGIN + "/src/features/generatedUi/LiveApp.tsx":
                response = req.fetch()
                req.fulfill(
                    response=response,
                    body=response.text().replace("dbfox-view://frame/", ORIGIN + "/frame/"),
                )
            elif (
                req.request.url.startswith(ORIGIN + "/")
                and req.request.method == "GET"
                and not req.request.url.startswith(ORIGIN + "/api/")
            ):
                req.continue_()
            else:
                req.abort()

        page.context.route("**/*", route)
        page.goto(ORIGIN + "/verify")
        page.evaluate(
            """async block=>{
          const refresh=(await import('/@react-refresh')).default;
          refresh.injectIntoGlobalHook(window);
          window.$RefreshReg$=()=>{};window.$RefreshSig$=()=>x=>x;
          window.__vite_plugin_react_preamble_installed__=true;
          await import('/src/styles/tokens.css');
          await import('/src/index.css');
          const React=await import('/node_modules/.vite/deps/react.js');
          const DOM=await import('/node_modules/.vite/deps/react-dom_client.js');
          const {InteractiveDocument}=await import('/src/features/generatedUi/InteractiveDocument.tsx');
          DOM.default.createRoot(document.getElementById('root')).render(React.default.createElement(InteractiveDocument,{block,dock:true}));
        }""",
            dict(raw=raw, app=kind == "app", offset=0, end=len(raw), streaming=False),
        )
        page.wait_for_selector("#root > *", state="attached")

        def capture(label):
            page.wait_for_timeout(400)
            page.screenshot(path=output / (label + ".png"), full_page=True)
            report["states"].append(
                dict(
                    label=label,
                    chart_marks=page.locator(".gui-chart svg .mark-rect.role-mark path").evaluate_all(
                        "marks=>marks.map(m=>m.getAttribute('aria-label'))"
                    ),
                    text=[f.locator("body").inner_text() for f in page.frames],
                    controls=[
                        f.locator("input,button,select").evaluate_all(
                            "els=>els.map(e=>[e.type,e.value,e.innerText])"
                        )
                        for f in page.frames
                    ],
                )
            )

        capture("initial")
        if load(outcome)["case"] in {"sim", "revise", "price", "edit"}:
            for frame in page.frames:
                sliders = frame.locator('input[type="range"]')
                if sliders.count():
                    if load(outcome)["case"] == "edit":
                        option = frame.locator("select option").filter(has_text="直营")
                        if option.count() == 1:
                            frame.locator("select").select_option(value=option.get_attribute("value"))
                        else:
                            frame.get_by_role("radio", name=re.compile("直营")).check()
                        capture("direct")
                    for i in range(sliders.count()):
                        sliders.nth(i).press("Home")
                    capture("min")
                    for i in range(sliders.count()):
                        sliders.nth(i).press("End")
                    capture("max")
                    reset = frame.get_by_role("button", name=re.compile("复位|重置"))
                    if reset.count() == 1:
                        reset.click()
                        capture("reset")
        browser.close()
    (output / "render.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8"
    )
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("outcome", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    print(inspect(args.outcome, args.out))
