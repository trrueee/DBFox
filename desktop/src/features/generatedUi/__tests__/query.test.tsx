import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { InteractiveDocument } from "../InteractiveDocument";
import { queryApplication } from "../workspace";
import { currentWork, summarizeState, trackView } from "../workContext";
import { useWorkspaceStore } from "../../../stores/workspaceStore";

vi.mock("../workspace", () => ({ queryApplication: vi.fn() }));
afterEach(() => { cleanup(); vi.useRealTimers(); });

it("reviews once and refreshes the same definition with only the latest declared values", async () => {
  vi.useFakeTimers();
  const read = vi.mocked(queryApplication);
  const base = {version:"v", resourceVersion:"v", fingerprint:"review"};
  read.mockResolvedValueOnce({...base, rows:null, review_sql:"SELECT approved"})
    .mockResolvedValue({...base, rows:[{k:"answer"}], fingerprint:"result"});
  const raw = `{"state":{"n":1,"other":3},"query":{"database":"db","sql":"SELECT k FROM t WHERE id=:n","params":["n"]},"fields":["k"]}
<input type="range" data-bind="n"><output data-each="rows" data-text="datum.k"></output>`;
  render(<InteractiveDocument block={{raw, app:false, offset:0, end:raw.length, streaming:false}}
    workspace={{projectId:"p",generation:"g",path:"report.md"}}/>);
  const move = (value: string) => fireEvent.change(screen.getByRole("slider"), { target:{value} });
  move("2");
  expect(read).not.toHaveBeenCalled();
  await act(async () => { fireEvent.click(screen.getByText("运行查询")); });
  expect(screen.getByText("SELECT approved")).toBeTruthy();
  await act(async () => { fireEvent.click(screen.getByText("确认此查询")); });
  expect(screen.getByText("answer")).toBeTruthy();
  move("3");
  move("4");
  expect(screen.queryByText("answer")).toBeNull();
  await act(async () => { await vi.advanceTimersByTimeAsync(300); });
  expect(read).toHaveBeenCalledTimes(3);
  expect(read.mock.calls[2][3]).toEqual({n:4});
  expect(read.mock.calls[2][4]).toEqual({version:"v",approval:"review"});
  fireEvent.click(screen.getByText("清除数据"));
  move("5");
  await act(async () => { await vi.advanceTimersByTimeAsync(300); });
  expect(read).toHaveBeenCalledTimes(3);
});

it("only describes a focused, mounted view in the same project and conversation", () => {
  const previous = useWorkspaceStore.getState();
  const element = document.createElement("section");
  document.body.appendChild(element);
  const remove = trackView(element,{session:"s",project:"p",read:()=>summarizeState({n:42,token:"hidden",items:[{k:1}]})});
  try {
    useWorkspaceStore.setState({activeProjectId:"p",mainSurfaceByProject:{p:{kind:"conversation",conversationId:"s"}}});
    fireEvent.pointerDown(element);
    expect(currentWork("s","p")).toEqual({parameters:{n:42},omitted_parameters:["items"]});
    expect(currentWork("s","other")).toBeUndefined();
    expect(currentWork("other","p")).toBeUndefined();
    remove();
    expect(currentWork("s","p")).toBeUndefined();
  } finally {
    remove();
    element.remove();
    useWorkspaceStore.setState(previous);
  }
});

it("follows the active project file after switching from an inline view", () => {
  const previous = useWorkspaceStore.getState();
  const inline = document.createElement("section");
  const file = document.createElement("section");
  document.body.append(inline, file);
  const releaseInline = trackView(inline,{project:"p",session:"s",read:()=>({title:"inline"})});
  const releaseFile = trackView(file,{project:"p",path:"calc.md",read:()=>({title:"saved",parameters:{n:2}})});
  try {
    useWorkspaceStore.setState({activeProjectId:"p",mainSurfaceByProject:{p:{kind:"conversation",conversationId:"s"}}});
    fireEvent.pointerDown(inline);
    expect(currentWork("s","p")).toMatchObject({title:"inline"});
    useWorkspaceStore.getState().openDockTab({
      viewKey:"calc",viewType:"dbfox.workspace.file",projectId:"p",title:"calc.md",closeable:true,
      target:{type:"object",object:{kind:"dbfox.workspace.file",id:"calc.md",version:"v"},locator:"calc.md"},
    });
    expect(currentWork("s","p")).toEqual({title:"saved",parameters:{n:2}});
  } finally {
    releaseFile();
    releaseInline();
    file.remove();
    inline.remove();
    useWorkspaceStore.setState(previous);
  }
});
