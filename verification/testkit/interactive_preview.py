"""Offline Playwright smoke for the production guest and CSP, with synthetic data only."""
import json
from pathlib import Path
import subprocess
import sys

from playwright.sync_api import sync_playwright


ROOT = Path(__file__).resolve().parents[2]
APP = """
<select id="region"><option value="a">West</option><option value="b">East</option></select>
<input type="password" value="excluded">
<input type="number" id="price" min="1" max="20" value="1">
<button>Calculate</button><output></output>
<script>
  let last = 0;
  dbfox.describeSelection(() => 'last=' + last);
  document.querySelector('button').onclick = () => setTimeout(() => {
    last = Number(price.value) * (region.value === 'b' ? 2 : 1);
    document.querySelector('output').textContent = 'Total ' + last;
  }, 320);
</script>
"""


def main():
    frame = json.loads(subprocess.check_output([
        "node", "--experimental-strip-types", "--input-type=module", "-e", """
        import {viewResponse} from './desktop/main/appProtocol.ts';
        const r = viewResponse(new Request('dbfox-view://frame/app'), 'https://host.invalid');
        console.log(JSON.stringify({body:await r.text(), headers:Object.fromEntries(r.headers)}));
        """,
    ], cwd=ROOT))
    guest = (ROOT / "desktop/src/features/generatedUi/guest.js").read_text(encoding="utf-8")
    with sync_playwright() as runtime:
        browser = runtime.chromium.launch(executable_path=sys.argv[1] if len(sys.argv) > 1 else None)
        page = browser.new_page()
        page.route("**/*", lambda route: route.abort())
        page.route("https://host.invalid/", lambda route: route.fulfill(content_type="text/html", body="<body/>"))
        page.route("https://view.invalid/", lambda route: route.fulfill(**frame))
        page.goto("https://host.invalid/")

        def run(width, body, actions):
            result = page.evaluate("""([guest,width,body,actions]) => new Promise((resolve,reject) => {
              const timer = setTimeout(() => reject(Error('no observation')), 8000);
              const f = document.createElement('iframe');
              f.inert = actions !== null;
              f.sandbox = 'allow-scripts';
              f.width = width;
              f.src = 'https://view.invalid/';
              f.onload = () => {
                const {port1,port2} = new MessageChannel();
                f.contentWindow.postMessage(guest,'*',[port2]);
                port1.onmessage = ({data}) => {
                  if (data.type === 'ready' && !actions) port1.postMessage({type:'share'});
                  if (data.type === 'preview' || data.type === 'ask') {
                    clearTimeout(timer);
                    port1.close();
                    f.remove();
                    resolve(data.value);
                  }
                };
                port1.postMessage({type:'start',body,actions,input:{state:{},data:{},sources:{}},tokens:{},libraries:[]});
              };
              document.body.replaceChildren(f);
            })""", [guest, width, body, actions])
            assert "excluded" not in result
            if actions is None:
                return result
            report = json.loads(result)
            assert report["width"] == width, report
            return report

        actions = [{"target": "#region", "value": "b"}, {"target": "#price", "value": "12"},
                   {"target": "Calculate", "expect_text": "Total 24"}]
        broken = run(390, APP.replace("output').textContent", "missing').textContent"), actions)
        assert broken["completed"] == 2 and "missing" in broken["steps"][-1]["errors"]
        assert broken["stopped"] and not broken["steps"][-1]["matched"]
        for width in (320, 390, 760):
            fixed = run(width, APP, actions)
            assert fixed["completed"] == 3 and fixed["steps"][-1]["matched"]
            assert fixed["steps"][-1]["selection"] == "last=24"
            assert all(not step["errors"] and not step["overflow"] for step in fixed["steps"])
        invalid = run(390, APP, [{"target": "#price", "value": "21"}, *actions])
        assert invalid["stopped"] and not invalid["completed"]
        share = run(390, APP, None)
        assert "last=0" in share and "West" in share
        clipped = run(320, '<div style="width:24px;overflow:hidden;white-space:nowrap">123456789</div>', [])
        assert clipped["steps"][0]["clipped"] == ["123456789"]
        plots = run(390, '<svg width="220" height="80"><text y="30">first</text>'
                    '<text y="30">second</text><circle r="5"/></svg><canvas width="120"></canvas>', [])
        svg, canvas = plots["steps"][0]["graphics"]
        assert svg["marks"] == 1 and svg["possibleLabelOverlaps"] == [["first", "second"]]
        assert canvas["bitmap"][0] == 120
        browser.close()
        print("Preview smoke passed at 320, 390 and 760 px")


if __name__ == "__main__":
    main()
