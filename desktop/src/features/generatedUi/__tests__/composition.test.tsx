import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { InteractiveDocument } from "../InteractiveDocument";
import { header } from "../template";

afterEach(cleanup);
function documentView(raw: string) {
  return <InteractiveDocument block={{ raw, app: false, streaming: false, offset: 0, end: raw.length }}/>;
}

it("keeps keyed edits through sorting, applies atomic patches and derives totals", () => {
  const raw = `{"state":{"items":[{"id":1,"x":4},{"id":2,"x":6}],"next":3},"computed":{"ordered":{"from":"items","sort":"datum.x"},"series":{"from":"items","filter":"datum.x > 0","map":"{y:datum.x*2}"},"total":"sum(series,'y')"}}
<div data-each="ordered" data-key="id"><input type="number" data-bind="items[].x"><button data-update="{items:remove(items,datum)}">Remove</button></div>
<output data-text="total"></output>
<button data-update="{items:append(items,{id:next,x:1}),next:next+1}">Add</button>`;
  render(documentView(raw));
  const input = screen.getAllByRole("spinbutton")[0];
  fireEvent.change(input, { target: { value: "9" } });
  expect(screen.getAllByRole("spinbutton")[1]).toBe(input);
  expect(screen.getByText("30")).toBeTruthy();
  fireEvent.click(screen.getAllByText("Remove")[0]);
  fireEvent.click(screen.getByText("Add"));
  fireEvent.click(screen.getByText("Add"));
  expect(screen.getByText("22")).toBeTruthy();
});

it("scopes SVG references and allows layout but no network or host positioning", () => {
  const raw = `{}
<div style="display:grid;position:fixed;color:url(https://invalid);grid-template-columns:1fr 2fr">
<svg><defs><linearGradient id="tone"><stop stop-color="red"/></linearGradient></defs><rect fill="url(#tone)" stroke="url(//invalid)"/></svg></div>`;
  const before = document.adoptedStyleSheets?.length ?? 0;
  const {container, unmount} = render(<>{documentView(raw)}{documentView(raw)}</>);
  const [a,b] = container.querySelectorAll("rect");
  expect(a.getAttribute("fill")).not.toBe(b.getAttribute("fill"));
  expect(a.getAttribute("stroke")).toBeNull();
  expect(container.querySelector("[style]")).toBeNull();
  const ids = Array.from(container.querySelectorAll("[data-gui-rule]"), node => node.getAttribute("data-gui-rule"));
  expect(new Set(ids).size).toBe(2);
  const sheets = document.adoptedStyleSheets.slice(before);
  expect(sheets).toHaveLength(2);
  for (const [index, sheet] of sheets.entries()) {
    const rule = sheet.cssRules[0] as CSSStyleRule;
    expect(rule.selectorText).toBe(`[data-gui-rule="${ids[index]}"]`);
    expect(rule.style.getPropertyValue("display")).toBe("grid");
    expect(rule.style.getPropertyValue("grid-template-columns")).toBe("1fr 2fr");
    expect(rule.style.length).toBe(2);
  }
  unmount();
  expect(document.adoptedStyleSheets).toHaveLength(before);
  expect(header.safeParse({state:{a:1},sources:{a:{file:"x.arrow",fields:["x"]}}}).success).toBe(false);
});

it("explains reserved result names and collection bindings without running a query", () => {
  const view = render(documentView('{"computed":{"rows":[{"x":"value"}]}}\n<p/>'));
  expect(screen.getByRole("alert").textContent).toContain("computed.series");
  view.rerender(documentView('{"query":{"database":"db","sql":"select k from t"},"fields":["k"]}\n<div data-each="query"></div>'));
  expect(screen.getByRole("alert").textContent).toContain('data-each="rows"');
  view.rerender(documentView('{"state":{"price":3},"computed":{"series":"[{x:price}]"}}\n<p data-each="series" data-text="datum.x"></p>'));
  expect(screen.getByText("3")).toBeTruthy();
});

it("supports quoted field names in derived records and rejects unsafe keys", () => {
  const view = (field: string) => documentView(JSON.stringify({
    state: { price: 3 }, computed: { series: `[{"${field}":price*2}]` },
  }) + '\n<p data-each="series" data-text="datum[\'日贡献\']"></p>');
  const doc = render(view("日贡献"));
  expect(screen.getByText("6")).toBeTruthy();
  for (const key of ["constructor", "__proto__", "prototype"]) {
    doc.rerender(view(key));
    expect(screen.getByRole("alert")).toBeTruthy();
  }
});

it("pins an independent local scenario and restores it without changing the original defaults", () => {
  const raw = `{"state":{"price":4},"computed":{"amount":"price*2"}}
<input type="range" data-bind="price"><output data-text="amount"></output>`;
  render(documentView(raw));
  fireEvent.change(screen.getByRole("slider"), {target: {value:"6"}});
  fireEvent.click(screen.getByText("设为对比基准"));
  const [base, live] = screen.getAllByRole("slider");
  expect(base.closest("fieldset")?.disabled).toBe(true);
  fireEvent.change(live, {target:{value:"10"}});
  expect(screen.getByText("12")).toBeTruthy();
  expect(screen.getByText("20")).toBeTruthy();
  fireEvent.click(screen.getByText("恢复基准值"));
  expect(screen.getAllByText("12")).toHaveLength(2);
  fireEvent.click(screen.getByText("结束对比"));
  fireEvent.click(screen.getByText("重置"));
  expect(screen.getByText("8")).toBeTruthy();
});

it.each(["format(serviceFee / 10000)", "fixed(1 / 0, 2)"])("explains invalid numeric output in %s", expression => {
  render(documentView(`{}\n<output data-text="${expression}"></output>`));
  expect(screen.getByRole("alert").textContent).toContain("有限数值");
});
