import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { MarkdownContent } from "../../workspace/queryResult/MarkdownContent";
import { InteractiveDocument } from "../InteractiveDocument";
import { compileTemplate } from "../template";

afterEach(cleanup);

const start = '说明\n\n```dbfox-ui\n{"title":"尺寸","state":{"w":12}}\n';
const slider = '<label>宽度<input type="range" data-bind="w"></label>\n';
const graph = '<svg viewBox="0 0 100 20"><rect :width="w" height="20" /></svg>\n';
const end = '<output data-text="w * 2"></output>\n```\n\n后文';
function message(content: string, streaming = false) {
  return <MarkdownContent content={content} streaming={streaming}
    renderBlock={block => <InteractiveDocument block={block} />} />;
}

describe("interactive Markdown", () => {
  it("renders display math as MathML without interpreting currency as math", async () => {
    const view = render(message("$5 and $10\n\n$$\nx^2\n$$"));
    expect(screen.getByText("$5 and $10")).toBeTruthy();
    expect(await screen.findByText("x", {}, { timeout: 4000 })).toBeTruthy();
    expect(view.container.querySelector("math msup")).toBeTruthy();
  });
  it("retains completed elements across deltas, activates only at delivery and updates SVG locally", () => {
    const view = render(message(start + slider + "<svg", true));
    const control = screen.getByRole("slider");
    expect(control.closest("[inert]")).toBeTruthy();
    view.rerender(message(start + slider + graph + "<output", true));
    expect(screen.getByRole("slider")).toBe(control);
    view.rerender(message(start + slider + graph + end));
    fireEvent.change(screen.getByRole("slider"), { target: { value: "29" } });
    expect(screen.getByText("58")).toBeTruthy();
    expect(view.container.querySelector("rect")?.getAttribute("width")).toBe("29");
    expect(screen.getByText("后文")).toBeTruthy();
  });
  it("leaves interrupted answers as code and ignores executable markup", () => {
    const view = render(message(start + slider));
    expect(screen.queryByRole("slider")).toBeNull();
    view.rerender(message(start + '<script>danger()</script><iframe></iframe><img src="https://example.org">' +
      '<button onclick="danger()" style="position:fixed">按钮</button>\n```'));
    expect(view.container.querySelector("iframe,script,img,[onclick],[style*=fixed]")).toBeNull();
    expect(screen.getByText("按钮").hasAttribute("disabled")).toBe(true);
  });
  it("iterates fields without evaluating input values or arbitrary functions", () => {
    const doc = compileTemplate('<p data-each="rows" data-if="datum.n > 1" data-text="datum.name"></p>');
    render(<>{doc({}, [{n:1,name:"hidden"},{n:2,name:"<img>"}], () => {})}</>);
    expect(screen.queryByText("hidden")).toBeNull();
    expect(screen.getByText("<img>")).toBeTruthy();
    for (const expr of ["constructor(0)", "datum.constructor", "window.open(1)", "fetch(1)"]) {
      expect(() => compileTemplate('<p data-text="' + expr + '"></p>')({}, [], () => {})).toThrow();
    }
  });
});
