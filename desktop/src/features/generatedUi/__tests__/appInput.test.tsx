import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { InteractiveDocument } from "../InteractiveDocument";
import { LiveApp } from "../LiveApp";
import { PreviewRun } from "../PreviewRun";
import type { AssistantMessageItem } from "../../../types/conversation";
import { readColumnarPage } from "../workspace";

vi.mock("../workspace", () => ({ readColumnarPage: vi.fn() }));
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

it("runs an isolated copy and rejects undeclared patches without accepting a late success", () => {
  const finish = vi.fn();
  const port = {postMessage:vi.fn(),close:vi.fn(),onmessage:vi.fn<(event:{data:unknown})=>void>()};
  vi.stubGlobal("MessageChannel", class { port1 = port; port2 = {}; });
  const actions = [{target:"Go",expect_text:"42"}];
  const source = '{"title":"试算","state":{"n":1}}\n<button>Go</button>';
  render(<PreviewRun request={{source,width:390,actions}} finish={finish}/>);
  const frame = screen.getByTitle("试算") as HTMLIFrameElement;
  expect(frame.closest("[data-preview-width]")?.getAttribute("data-preview-width")).toBe("390");
  expect(frame.getAttribute("height")).toBe("850");
  vi.spyOn(frame.contentWindow!, "postMessage").mockImplementation(() => {});
  fireEvent.load(frame);
  expect(port.postMessage.mock.calls[0][0]).toMatchObject({
    type:"start",actions,input:{state:{n:1},sources:{},data:{}},libraries:[],
  });
  const send = (type:string,value:string) => act(() => port.onmessage({data:{type,value}}));
  send("ask","unexpected");
  expect(screen.queryByText("unexpected")).toBeNull();
  send("patch",'{"n":42}');
  expect(port.postMessage.mock.calls.at(-1)![0].input.state).toEqual({n:42});
  send("patch",'{"sql":"forbidden"}');
  send("preview","late");
  expect(finish).toHaveBeenCalledExactlyOnceWith(expect.stringContaining("Invalid"));
});

it("does not mount an app with a file binding during preview", () => {
  const finish = vi.fn();
  const source = '{"file":"data.parquet","fields":["k"]}\n<p>Data</p>';
  const view = render(<PreviewRun request={{source,width:320,actions:[]}} finish={finish}/>);
  expect(view.container.querySelector("iframe")).toBeNull();
  expect(finish).toHaveBeenCalledWith(expect.stringContaining("Invalid header"));
});

it("previews a bound program with projected synthetic rows without opening its project data", () => {
  const port = {postMessage:vi.fn(),close:vi.fn()};
  vi.stubGlobal("MessageChannel", class { port1 = port; port2 = {}; });
  const source = '{"title":"估算","file":"model/out.parquet","fields":["fee"],"delivery":"complete"}\n<output></output>';
  const fixtures = '{"rows":[{"fee":4}]}';
  const read = vi.mocked(readColumnarPage);
  read.mockClear();
  render(<PreviewRun request={{source,width:390,actions:[],fixtures}} finish={vi.fn()}/>);
  const frame = screen.getByTitle("估算") as HTMLIFrameElement;
  vi.spyOn(frame.contentWindow!, "postMessage").mockImplementation(() => {});
  fireEvent.load(frame);
  expect(port.postMessage.mock.calls[0][0].input).toMatchObject({
    data:{rows:[{fee:4}]},sources:{rows:{version:"synthetic",status:"ready",total:1}},
  });
  expect(read).not.toHaveBeenCalled();
});

it("opens a delivered panel inside the answer only on request and releases it on stop", () => {
  const raw = '{"display":"panel","title":"七月调查"}\n<main>app</main>';
  const item: AssistantMessageItem = {
    id:"answer", session_id:"s", run_id:"r", revision:1, sequence:1, type:"message",
    status:"completed", created_at:"2026-12-26T00:00:00Z", payload:{
      role:"assistant", phase:"final_answer", completion_disposition:"complete", limitation_codes:[],
      content:raw, artifact_refs:[], evidence:[],
    },
  };
  const block = {app:true,offset:0,end:raw.length,streaming:false,raw};
  const view = render(<InteractiveDocument item={item} block={block}/>);
  expect(view.container.querySelector("iframe")).toBeNull();
  expect(screen.getByText("在工作区运行")).toBeTruthy();
  fireEvent.click(screen.getByText("在对话中运行"));
  expect(screen.getByTitle("七月调查").getAttribute("sandbox")).toBe("allow-scripts");
  fireEvent.click(screen.getByText("停止运行"));
  expect(view.container.querySelector("iframe")).toBeNull();
  view.rerender(<InteractiveDocument item={item} block={{...block,raw:raw.replace("panel","inline")}}/>);
  expect(screen.getByTitle("七月调查")).toBeTruthy();
});

it("offers a reviewed repair draft without reflecting messages from the guest", () => {
  const repair = vi.fn();
  const port = {postMessage:vi.fn(), close:vi.fn(), onmessage:vi.fn<(event:{data:unknown})=>void>()};
  vi.stubGlobal("MessageChannel", class { port1 = port; port2 = {}; });
  render(<LiveApp body="" title="调查" inline vega={false} input={{state:{},data:{},sources:{}}}
    read={vi.fn()} patch={vi.fn()} repair={repair}/>);
  const frame = screen.getByTitle("调查") as HTMLIFrameElement;
  vi.spyOn(frame.contentWindow!, "postMessage").mockImplementation(() => {});
  fireEvent.load(frame);
  const send = (type:string, value:string) => act(() => port.onmessage({data:{type,value}}));
  send("error","untrusted private message");
  expect(screen.getByRole("status").textContent).not.toContain("private");
  send("error","missing");
  send("ready","");
  expect(repair).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("将修复请求加入草稿"));
  expect(repair).toHaveBeenCalledWith(expect.stringContaining("页面元素"));
  expect(screen.getByTitle("调查")).toBe(frame);
});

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
