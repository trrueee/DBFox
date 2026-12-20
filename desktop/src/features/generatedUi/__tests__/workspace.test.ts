import { afterEach, expect, it, vi } from "vitest";
import { invokeBoundDlcOperation } from "../../dlc/extensionHost";
import { useWorkspaceStore } from "../../../stores/workspaceStore";
import { readWorkspaceRows, saveDocument } from "../workspace";

vi.mock("../../dlc/extensionHost", () => ({ invokeBoundDlcOperation: vi.fn() }));
const call = vi.mocked(invokeBoundDlcOperation);
const original = useWorkspaceStore.getState();
afterEach(() => { useWorkspaceStore.setState(original); call.mockReset(); });
const binding = { binding: { project_id: "p", binding_generation: "rev" } };
const first = { path: "rows.json", offset: 0, next_offset: 1, content: "[", sha256: "a", content_truncated: true };
const last = { path: "rows.json", offset: 1, content: '{"n":"9007199254740993","private":"excluded"}]',
  sha256: "a", content_truncated: false };

it("reads only the requested fields from one version and rejects a file changed mid-read", async () => {
  useWorkspaceStore.setState({ activeProjectId: "p" });
  const read = () => readWorkspaceRows(undefined, "p", first.path, ["n"], new AbortController().signal, "rev");
  call.mockResolvedValueOnce(binding).mockResolvedValueOnce(first).mockResolvedValueOnce(last);
  expect((await read()).rows).toEqual([{ n: "9007199254740993" }]);
  call.mockResolvedValueOnce(binding).mockResolvedValueOnce(first).mockResolvedValueOnce({ ...last, sha256: "b" });
  await expect(read()).rejects.toThrow();
});

it("does not write to the new project after the user changes scope", async () => {
  useWorkspaceStore.setState({ activeProjectId: "p", mainSurfaceByProject: { p: { kind: "conversation", conversationId: "s" } } });
  call.mockImplementationOnce(async () => {
    useWorkspaceStore.setState({ activeProjectId: "other" });
    return binding;
  });
  await expect(saveDocument("s", "p", "doc", false, new AbortController().signal)).rejects.toThrow();
  expect(call).toHaveBeenCalledTimes(1);
});
