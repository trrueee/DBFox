// Loaded as text. This code only runs in the opaque, sandboxed document.
window.startView = function startView(port) {
  const listeners = new Set();
  let describeSelection;
  let input;
  let seed;
  const send = (type, value) => port.postMessage({ type, value });
  const faults = new Set();
  function fault(code) {
    faults.add(code);
    send("error", code);
  }
  // Keep exception messages, source URLs and data inside the sandbox.
  function problem(error) {
    let code = "script";
    try {
      if (error instanceof EvalError) code = "eval";
      else if (error instanceof SyntaxError) code = "syntax";
      else if (error instanceof ReferenceError) code = "reference";
      else if (error instanceof TypeError && /\b(null|undefined)\b/.test(error.message)) code = "missing";
    } catch { /* Application code can throw arbitrary objects. */ }
    fault(code);
  }
  window.addEventListener("error", event => problem(event.error));
  window.addEventListener("unhandledrejection", event => problem(event.reason));
  window.addEventListener("securitypolicyviolation", event => {
    if (event.blockedURI === "eval" && event.effectiveDirective === "script-src") fault("eval");
  });

  function controls() {
    const selector = 'button,summary,select,input:is([type=range],[type=number],[type=checkbox],[type=radio]),[role=button],[role=tab],[data-evidence],[aria-selected],[aria-pressed]';
    return Array.from(document.querySelectorAll(selector)).filter(el =>
      el.checkVisibility({visibilityProperty:true,opacityProperty:true}) && !el.closest('[inert],[hidden]') &&
      !el.closest('input:not([type=range],[type=number],[type=checkbox],[type=radio]),textarea,[contenteditable]'));
  }
  function describe(el, index) {
    const label = (el.getAttribute('aria-label') || el.labels?.[0]?.innerText || el.innerText || el.id || el.name || el.tagName)
      .trim().replace(/\s+/g,' ').slice(0,90);
    const selected = el.matches('[aria-selected=true],[aria-pressed=true],.active,:checked');
    const value = el.tagName === 'SELECT' ? Array.from(el.selectedOptions, o => o.text).join(', ') :
      el.matches('input[type=range],input[type=number]') ? el.value : undefined;
    const limits = el.matches('input[type=range],input[type=number]') ?
      {min:el.min || undefined,max:el.max || undefined,step:el.step || undefined} : {};
    return {index,label,type:el.type || el.tagName,id:el.id ? '#' + el.id.slice(0,96) : undefined,
      disabled:el.matches(':disabled,[aria-disabled=true]') || undefined,
      ...limits,selected:selected || undefined,value:value?.slice(0,90)};
  }
  function selection() {
    try {
      const summary = describeSelection?.();
      return typeof summary === 'string' ? summary.trim().slice(0,1200) : '';
    } catch (error) { problem(error); return ''; }
  }
  function share() {
    const choices = controls().map(describe).filter(c => c.selected || c.value !== undefined)
      .map(c => c.label + (c.value === undefined ? '（已选）' : ' = ' + c.value));
    const summary = selection();
    if (summary) choices.unshift('应用提供的说明：' + summary);
    for (const [alias, source] of Object.entries(input.sources)) {
      choices.push(alias + ' · ' + source.status + (source.status === 'ready'
        ? ' · ' + source.delivery + ' · ' + source.returned + '/' + source.total +
          (source.page ? ' · 第 ' + source.page + ' 页' : '') +
          (source.observedAt ? ' · ' + source.observedAt : '') : ''));
    }
    send('ask', choices.length ? ('请结合当前应用选项继续分析。\n' + choices.join('\n')).slice(0,3900) :
      '没有识别到已选标签、滑块或下拉选项。请根据当前应用说明需要补充的参数。');
  }
  function visibleText() {
    // innerText falls back to raw textContent (including scripts) on unrendered nodes.
    return document.body.checkVisibility({visibilityProperty:true,opacityProperty:true})
      ? document.body.innerText : '';
  }
  function bounds(el) {
    const {x,y,width,height} = el.getBoundingClientRect();
    return [x,y,width,height].map(Math.round);
  }
  function graphic(el) {
    const box = bounds(el);
    const svg = el.localName === 'svg';
    const labels = svg ? Array.from(el.querySelectorAll('text')).slice(0,40)
      .filter(node => node.checkVisibility({visibilityProperty:true,opacityProperty:true})) : [];
    const rects = labels.map(node => node.getBoundingClientRect());
    const overlaps = [];
    for (let i=0; i<rects.length && overlaps.length<4; i++) {
      const a = rects[i];
      const j = rects.findIndex((b,j) => j<i &&
        Math.min(a.right,b.right)-Math.max(a.left,b.left)>2 &&
        Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top)>2);
      if (j>=0) overlaps.push([labels[j],labels[i]].map(node => node.textContent.slice(0,40)));
    }
    return {type:el.localName,box,label:el.getAttribute('aria-label')?.slice(0,90),
      visible:!!(box[2] && box[3] && el.checkVisibility({visibilityProperty:true,opacityProperty:true})),
      marks:svg ? el.querySelectorAll('path,rect,line,circle,polygon,polyline,ellipse').length : undefined,
      possibleLabelOverlaps:overlaps.length ? overlaps : undefined,
      bitmap:svg ? undefined : [el.width,el.height]};
  }
  async function preview(actions) {
    const report = {width:innerWidth,steps:[],requested:actions.length,completed:0};
    let budget = 22000;
    for (const action of [null,...actions]) {
      if (action) {
        const els = controls();
        const matches = els.filter((el,i) => typeof action.target === 'number'
          ? i === action.target : action.target.startsWith('#')
            ? '#' + el.id === action.target : describe(el,i).label === action.target);
        const el = matches[0];
        if (matches.length !== 1 || el.matches(':disabled,[aria-disabled=true]')) {
          report.stopped = 'Control unavailable: ' + String(action.target).slice(0,90) +
            '. Use #id or index from the LAST step. Later actions were not run.';
          break;
        }
        if (action.value == null) {
          if (typeof el.click === 'function') el.click();
          else el.dispatchEvent(new MouseEvent('click',{bubbles:true,cancelable:true}));
        }
        else if (el.matches('input[type=range],input[type=number],select')) {
          const option = el.tagName === 'SELECT' && Array.from(el.options).find(o => o.value === action.value);
          if (el.tagName === 'SELECT' && (!option || option.matches(':disabled') || el.multiple)) {
            report.stopped = 'Choose an enabled option value in a single select.';
            break;
          }
          el.value = action.value;
          if (!option && (!el.value || !action.value.trim() || !el.validity.valid || Number(el.value) !== Number(action.value))) {
            report.stopped = 'Value unavailable or out of range. Check the last step.';
            break;
          }
          el.dispatchEvent(new Event('input',{bubbles:true}));
          el.dispatchEvent(new Event('change',{bubbles:true}));
        } else {
          report.stopped = 'Only ranges, numbers and selects accept a value.';
          break;
        }
      }
      await new Promise(resolve => setTimeout(resolve, 180));
      const expected = action?.expect_text;
      const deadline = performance.now() + 2000;
      let text = visibleText();
      while (expected && !text.includes(expected) && performance.now() < deadline) {
        await new Promise(resolve => setTimeout(resolve, 80));
        text = visibleText();
      }
      const els = controls();
      const graphics = document.querySelectorAll('svg,canvas');
      const clipped = Array.from(document.querySelectorAll('body *')).filter(el =>
        el.clientWidth && el.scrollWidth > el.clientWidth + 1 && ['hidden','clip'].includes(getComputedStyle(el).overflowX));
      const step = {text:text.slice(0,2200),selection:selection() || undefined,
        graphics:Array.from(graphics).slice(0,8).map(graphic),
        documentHeight:document.documentElement.scrollHeight,
        matched:expected ? text.includes(expected) : undefined,
        controls:els.slice(0,60).map((el,i) => ({
          ...describe(el,i),box:bounds(el),
          options:el.tagName === 'SELECT' ? Array.from(el.options).filter(o => !o.matches(':disabled'))
            .slice(0,12).map(o => [o.text.slice(0,60),o.value.slice(0,90)]) : undefined,
        })),errors:[...faults],
        partial:text.length>2200 || els.length>60 || graphics.length>8,overflow:document.documentElement.scrollWidth-innerWidth,
        clipped:clipped.slice(0,6).map(el => el.innerText?.slice(0,60))};
      budget -= JSON.stringify(step).length;
      if (budget < 0) { report.stopped='Observation capacity reached.'; break; }
      report.steps.push(step);
      if (step.matched === false) {
        report.stopped = 'Expected text missing after action ' + (report.completed + 1) + ': ' + expected;
        break;
      }
      if (action) report.completed++;
    }
    send('preview',JSON.stringify(report));
  }

  function receive(next) {
    input = next;
    if (!seed.textContent) seed.textContent = JSON.stringify({state:input.state, data:input.data});
    for (const fn of listeners) {
      try { fn(input); } catch (error) { problem(error); }
    }
  }
  function theme(tokens) {
    for (const [key, value] of Object.entries(tokens)) document.documentElement.style.setProperty(key, value);
  }
  function script(text) {
    const element = document.createElement("script");
    element.textContent = text;
    document.head.append(element);
  }
  const api = {
    describeSelection(fn) { describeSelection = fn; },
    get input() { return input; },
    onInput(fn) {
      listeners.add(fn);
      fn(input);
      return () => listeners.delete(fn);
    },
    setState: patch => send("patch", JSON.stringify(patch)),
    ask: text => send("ask", text),
    refresh: (name = "rows") => send("read", { name }),
    page: (name, page) => send("read", { name, page }),
    // Keep the full Vega grammar inside this isolated context.
    chart(target, spec, rows = []) {
      const colors = getComputedStyle(document.documentElement);
      const color = key => colors.getPropertyValue(key).trim();
      const labels = { titleColor: color("--ink"), labelColor: color("--muted") };
      const options = {
        background: "transparent",
        mark: { color: color("--accent") },
        axis: { ...labels, gridColor: color("--line"), domainColor: color("--line") },
        legend: labels,
        title: { color: color("--ink") },
        view: { stroke: null },
      };
      const runtime = window.vegaLite.compile({
        data: { name: "source" }, ...spec, config: { ...options, ...spec.config },
      }).spec;
      const view = new window.vega.View(window.vega.parse(runtime), { renderer: "svg", container: target, hover: true });
      if (!spec.data && runtime.data?.some(entry => entry.name === "source")) view.data("source", rows);
      view.runAsync().catch(problem);
      return view;
    },
  };
  window.dbfox = Object.freeze(api);
  window.dbfoxPreview = Object.freeze({ submit: api.ask });
  port.onmessage = async ({data}) => {
    if (data.type === "share") return share();
    if (data.type === "theme") return theme(data.tokens);
    if (data.type === "input") return receive({ ...data.input, data: { ...input.data, ...data.input.data } });
    if (data.type !== "start" || seed) return;
    if (data.actions) {
      // A cross-process iframe can receive its port before the first layout.
      while (!innerWidth || !innerHeight) await new Promise(resolve => setTimeout(resolve, 40));
    }
    const parsed = new DOMParser().parseFromString(data.body, "text/html");
    const style = document.createElement("style");
    style.textContent = `
      :root { color-scheme:var(--scheme); color:var(--ink); font:14px/1.5 system-ui,sans-serif; }
      body { margin:0; overflow-wrap:anywhere; }
      *, *::before, *::after { box-sizing:border-box; }
      input,button,select,textarea { font:inherit; color:inherit; accent-color:var(--accent); max-width:100%; min-width:0; }
      :where(output,td,th) { font-variant-numeric:tabular-nums; overflow-wrap:normal; }
      :where(output) { display:inline-block; max-width:100%; overflow-x:auto; vertical-align:middle; }
      button,select,input:not([type=range],[type=radio],[type=checkbox]) {
        background:var(--surface); border:1px solid var(--line); border-radius:7px; padding:.35em .65em;
      }
      button,select,summary { cursor:pointer; }
      :focus-visible { outline:2px solid var(--accent); outline-offset:2px; }
      svg,canvas,img { max-width:100%; }
      :where(h1,h2,h3,p,figure) { margin:0 0 .6em; }
      @media (prefers-reduced-motion:reduce) { * { animation-duration:.01ms!important; transition-duration:.01ms!important; } }
    `;
    seed = document.createElement("script");
    seed.type = "application/json";
    seed.id = "dbfox-input";
    parsed.head.prepend(style, seed);
    // DOMParser keeps scripts inert. Activate inline application scripts only
    // after all content, the initial input and requested libraries are ready.
    const scripts = Array.from(parsed.querySelectorAll("script:not([src])")).filter(el =>
      ["", "text/javascript", "application/javascript", "module"].includes(el.type));
    document.replaceChild(document.adoptNode(parsed.documentElement), document.documentElement);
    theme(data.tokens);
    receive(data.input);
    for (const library of data.libraries) script(library);
    for (const el of scripts) {
      const live = document.createElement("script");
      live.type = el.type;
      live.textContent = el.textContent;
      el.replaceWith(live);
    }
    document.dispatchEvent(new Event("DOMContentLoaded", {bubbles:true}));
    window.dispatchEvent(new Event("load"));
    if (data.fit) {
      let height;
      const observe = new ResizeObserver(() => {
        const next = document.body.getBoundingClientRect().height;
        if (next > 0 && next !== height) send("height", height = next);
      });
      observe.observe(document.body);
    }
    send("ready");
    if (data.actions) preview(data.actions).catch(problem);
  };
};
