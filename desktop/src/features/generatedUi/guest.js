// Loaded as text. This code only runs in the opaque, sandboxed document.
window.startView = function startView(port) {
  const listeners = new Set();
  let input;
  let seed;
  const send = (type, value) => port.postMessage({ type, value });
  // Keep exception messages, source URLs and data inside the sandbox.
  function problem(error) {
    let code = "script";
    try {
      if (error instanceof EvalError) code = "eval";
      else if (error instanceof SyntaxError) code = "syntax";
      else if (error instanceof ReferenceError) code = "reference";
      else if (error instanceof TypeError && /\b(null|undefined)\b/.test(error.message)) code = "missing";
    } catch { /* Application code can throw arbitrary objects. */ }
    send("error", code);
  }
  window.addEventListener("error", event => problem(event.error));
  window.addEventListener("unhandledrejection", event => problem(event.reason));
  window.addEventListener("securitypolicyviolation", event => {
    if (event.blockedURI === "eval" && event.effectiveDirective === "script-src") send("error", "eval");
  });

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
  port.onmessage = ({data}) => {
    if (data.type === "theme") return theme(data.tokens);
    if (data.type === "input") return receive({ ...data.input, data: { ...input.data, ...data.input.data } });
    if (data.type !== "start" || seed) return;
    const parsed = new DOMParser().parseFromString(data.body, "text/html");
    const style = document.createElement("style");
    style.textContent = `
      :root { color-scheme:var(--scheme); color:var(--ink); font:14px/1.5 system-ui,sans-serif; }
      body { margin:0; overflow-wrap:anywhere; }
      *, *::before, *::after { box-sizing:border-box; }
      input,button,select,textarea { font:inherit; color:inherit; accent-color:var(--accent); }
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
  };
};
