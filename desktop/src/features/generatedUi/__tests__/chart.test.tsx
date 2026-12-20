import { cleanup, fireEvent, render, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { Chart } from "../Chart";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

it("renders and updates Vega marks in place and reports the selected datum", async () => {
  vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(400);
  await Promise.all([import("vega"), import("vega-lite")]);
  const pick = vi.fn();
  const spec = JSON.stringify({mark:"bar", encoding:{x:{field:"k",type:"nominal"},y:{field:"n",type:"quantitative"}}});
  const chart = (n: number) => <Chart spec={spec} data={[{k:"A",n}]} onPick={pick} label="Counts"/>;
  const view = render(chart(2));
  const bar = () => view.container.querySelector(".mark-rect.role-mark path");
  await waitFor(() => expect(bar()).toBeTruthy(), {timeout:5000});
  const svg = view.container.querySelector("svg");
  view.rerender(chart(5));
  await waitFor(() => expect(bar()?.getAttribute("aria-label")).toContain("5"));
  expect(view.container.querySelector("svg")).toBe(svg);
  fireEvent.click(bar()!);
  expect(pick).toHaveBeenCalledWith(expect.objectContaining({ k: "A", n: 5 }));
}, 20000);
