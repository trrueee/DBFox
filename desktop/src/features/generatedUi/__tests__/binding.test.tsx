import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { InteractiveDocument } from "../InteractiveDocument";
import { readColumnarPage } from "../workspace";

vi.mock("../workspace", () => ({ readColumnarPage: vi.fn() }));
afterEach(() => { cleanup(); vi.useRealTimers(); });

it("pins a grant for automatic refresh and clears it on user request", async () => {
  vi.useFakeTimers();
  const read = vi.mocked(readColumnarPage);
  read.mockResolvedValue({rows:[{k:"first"}],total:1,version:"v",generation:"g"});
  const raw = `{"state":{"n":1},"sources":{"series":{"file":"a.parquet","fields":["k"],"filters":[{"field":"x","operator":"gt","bind":"n"}]}}}
<input type="range" data-bind="n"><output data-each="series" data-text="datum.k"></output>`;
  render(<InteractiveDocument block={{raw, app:false, offset:0, end:raw.length, streaming:false}}
    workspace={{projectId:"p",generation:"g"}}/>);
  const move = (value: string) => fireEvent.change(screen.getByRole("slider"), { target:{value} });
  move("2");
  expect(read).not.toHaveBeenCalled();
  await act(async () => { fireEvent.click(screen.getByText("读取数据")); });
  expect(screen.getByText("first")).toBeTruthy();
  move("3");
  move("4");
  expect(screen.queryByText("first")).toBeNull();
  await act(async () => { await vi.advanceTimersByTimeAsync(300); });
  expect(read).toHaveBeenCalledTimes(2);
  expect(read.mock.calls[1][2]).toMatchObject({version:"v",filters:[{value:4}]});
  fireEvent.click(screen.getByText("清除数据"));
  move("5");
  await act(async () => { await vi.advanceTimersByTimeAsync(300); });
  expect(read).toHaveBeenCalledTimes(2);
});
