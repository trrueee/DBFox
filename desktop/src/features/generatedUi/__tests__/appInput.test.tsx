import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { InteractiveDocument } from "../InteractiveDocument";
import { readColumnarPage } from "../workspace";

vi.mock("../workspace", () => ({ readColumnarPage: vi.fn() }));
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

it("keeps one sandbox and sends only changed sources across the live channel", async () => {
  const send = vi.fn(), close = vi.fn();
  const port = {postMessage: send, close, onmessage: vi.fn<(event: {data: unknown}) => void>()};
  vi.stubGlobal("MessageChannel", class { port1 = port; port2 = {}; });
  const label = "</script><script>unsafe()</script>";
  const raw = JSON.stringify({state:{label,n:1},file:"x.arrow",fields:["k"],delivery:"complete"}) +
    "\n<!doctype html><main>app</main>";
  const view = render(<InteractiveDocument dock workspace={{projectId:"p",generation:"g"}}
    block={{ app:true, offset:0, end:raw.length, streaming:false, raw }}/>);
  const frame = view.container.querySelector("iframe")!;
  expect(frame.getAttribute("sandbox")).toBe("allow-scripts");
  const connect = vi.spyOn(frame.contentWindow!, "postMessage").mockImplementation(() => {});
  fireEvent.load(frame);
  expect(send.mock.calls[0][0].input.state).toEqual({label,n:1});
  const guest = (type:string, value:unknown) => act(() => port.onmessage({data:{type,value}}));
  guest("read", {name:"rows"});
  expect(readColumnarPage).not.toHaveBeenCalled();
  const rows = Array.from({length:27}, (_,k) => ({k}));
  vi.mocked(readColumnarPage).mockResolvedValue({rows, total:27, version:"v", generation:"g"});
  await act(async () => { fireEvent.click(screen.getByText("读取数据")); });
  expect(send.mock.calls.at(-1)![0].input).toMatchObject({
    sources:{rows:{total:27,returned:27,complete:true,status:"ready"}}, data:{rows}
  });
  guest("patch", '{"n":42}');
  expect(send.mock.calls.at(-1)![0].input).toMatchObject({state:{label,n:42}});
  expect(send.mock.calls.at(-1)![0].input.data).toEqual({});
  guest("patch", '{"file":"other.arrow"}');
  expect(screen.getByRole("alert")).toBeTruthy();
  expect(view.container.querySelector("iframe")).toBe(frame);
  expect(connect).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByText("停止运行"));
  expect(close).toHaveBeenCalled();
  expect(view.container.querySelector("iframe")).toBeNull();
});

it("does not launch an unfinished program or run saved project code on open", () => {
  const raw = '{"display":"inline"}\n<main>app</main>';
  const view = render(<InteractiveDocument dock block={{ app:true,offset:0,end:raw.length,streaming:true,raw }}/>);
  expect(view.container.querySelector("iframe")).toBeNull();
  view.rerender(<InteractiveDocument workspace={{projectId:"p",generation:"g"}}
    block={{ app:true,offset:0,end:raw.length,streaming:false,raw }}/>);
  expect(view.container.querySelector("iframe")).toBeNull();
  fireEvent.click(screen.getByText("运行应用"));
  expect(view.container.querySelector("iframe")).toBeTruthy();
});
