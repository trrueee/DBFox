import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { Feishu } from "../Feishu";

const bind = vi.hoisted(()=>vi.fn());
vi.mock("../../../lib/api/generated/sdk.gen",()=>({
  feishuLinks: async()=>({data:[]}),
  feishuPreview: async()=>({data:{
    app:"cli_test", peer:"ou_me", model:"test", fingerprint:"preview",
    resources:[["dbfox.data.database","database","1"]],
  }}),
  feishuBind: bind,
  piTasks: async()=>({data:[
    {id:"this",session:"s",revision:2,plan:{goal:"data quality"},status:"scheduled"},
    {id:"other",session:"x",revision:1,plan:{goal:"unrelated"},status:"scheduled"},
  ]}),
}));
vi.mock("../../../stores/workspaceStore",()=>({
  selectActiveConversationId: vi.fn(),useWorkspaceStore:()=>"s",
}));
vi.mock("../../../stores/conversationStore",()=>({useConversationStore:{}}));

afterEach(cleanup);
it("requires an identity preview and grants only chosen destinations", async()=>{
  render(<QueryClientProvider client={new QueryClient()}><Feishu/></QueryClientProvider>);
  fireEvent.click(screen.getByRole("button",{name:"飞书"}));
  fireEvent.click(await screen.findByRole("button",{name:"核对本机身份"}));
  expect(await screen.findByText(/ou_me/)).toBeTruthy();
  expect(bind).not.toHaveBeenCalled();
  const task=await screen.findByLabelText("data quality");
  expect(screen.queryByText("unrelated")).toBeNull();
  fireEvent.click(task);
  fireEvent.click(screen.getByRole("button",{name:"确认授权并关联"}));
  await waitFor(()=>expect(bind).toHaveBeenCalledWith({body:{
    session:"s",profile:"dbfox",fingerprint:"preview",incoming:false,replies:false,
    document:"",tasks:{this:2},
  },throwOnError:true}));
});
