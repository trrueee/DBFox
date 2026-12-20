import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { InteractiveDocument } from "../InteractiveDocument";

vi.mock("../../../components/resources/HtmlPreview", () => ({
  HtmlPreview: ({content, onParameters}: { content: string; onParameters: (s: string) => void }) =>
    <><pre data-testid="document">{content}</pre>
      <button onClick={() => onParameters('{"n":42}')}>Apply</button>
      <button onClick={() => onParameters('{"file":"other.arrow"}')}>Invalid</button></>,
}));
afterEach(cleanup);

it("seeds inert JSON and only accepts declared parameters from reviewed feedback", () => {
  const label = "</script><script>unsafe()</script>";
  const raw = JSON.stringify({state:{label,n:1}}) + "\n<!doctype html><main>app</main>";
  render(<InteractiveDocument dock block={{ app:true, offset:0, end:raw.length, streaming:false, raw }}/>);
  function input() {
    const html = screen.getByTestId("document").textContent!;
    expect(html.startsWith("<!--dbfox-offline-app-->")).toBe(true);
    const doc = new DOMParser().parseFromString(html, "text/html");
    expect(doc.scripts).toHaveLength(1);
    return JSON.parse(doc.getElementById("dbfox-input")!.textContent!);
  }
  expect(input().state).toEqual({label,n:1});
  fireEvent.click(screen.getByText("Apply"));
  fireEvent.click(screen.getByText("Invalid"));
  expect(screen.getByRole("alert")).toBeTruthy();
  expect(input().state).toEqual({label,n:42});
});
