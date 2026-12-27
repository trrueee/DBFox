import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { Feishu } from "../Feishu";

const bind = vi.hoisted(()=>vi.fn());
const disconnect = vi.hoisted(()=>vi.fn());
const links = vi.hoisted(()=>vi.fn(async ():Promise<{data:unknown[]}>=>({data:[]})));
vi.mock("../../../lib/api/generated/sdk.gen",()=>({
  feishuLinks: links,
  feishuDisconnect: disconnect,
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

afterEach(()=>{ cleanup(); vi.clearAllMocks(); });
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

it("clears dependent grants on opt-out and resets all choices when the CLI profile changes", async()=>{
  render(<QueryClientProvider client={new QueryClient()}><Feishu/></QueryClientProvider>);
  fireEvent.click(screen.getByRole("button",{name:"飞书"}));
  fireEvent.click(await screen.findByRole("button",{name:"核对本机身份"}));
  const incoming=await screen.findByLabelText(/接收本人/);
  const enable=()=>{
    fireEvent.click(screen.getByLabelText(/允许自动将/));
    fireEvent.change(screen.getByPlaceholderText(/文档 ID/),{target:{value:"doc123"}});
  };
  fireEvent.click(incoming);
  enable();
  fireEvent.click(incoming);
  fireEvent.click(incoming);
  expect((screen.getByLabelText(/允许自动将/) as HTMLInputElement).checked).toBe(false);
  expect((screen.getByPlaceholderText(/文档 ID/) as HTMLInputElement).value).toBe("");
  enable();
  fireEvent.click(await screen.findByLabelText("data quality"));
  fireEvent.change(screen.getByLabelText("CLI 配置名"),{target:{value:"another"}});
  fireEvent.click(screen.getByRole("button",{name:"核对本机身份"}));
  expect((await screen.findByLabelText(/接收本人/) as HTMLInputElement).checked).toBe(false);
  fireEvent.click(screen.getByRole("button",{name:"确认授权并关联"}));
  expect(bind).toHaveBeenCalledWith({body:{session:"s",profile:"another",fingerprint:"preview",
    incoming:false,replies:false,document:"",tasks:{}},throwOnError:true});
});

it.each([["pending","最近消息待发送"],["sent","最近消息已发送"],["uncertain","不会自动重发"]])(
  "reports %s without retrying delivery and requires confirmation before disconnect", async(state,label)=>{
    links.mockResolvedValueOnce({data:[{id:"link",session:"s",title:"销售",tasks:[],last_delivery:state}]});
    render(<QueryClientProvider client={new QueryClient()}><Feishu/></QueryClientProvider>);
    fireEvent.click(screen.getByRole("button",{name:/飞书/}));
    expect(await screen.findByText(new RegExp(label))).toBeTruthy();
    fireEvent.click(screen.getByText("断开并撤销关联"));
    fireEvent.click(screen.getByText("取消"));
    expect(disconnect).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("断开并撤销关联"));
    fireEvent.click(screen.getByText("确认断开"));
    await waitFor(()=>expect(disconnect).toHaveBeenCalledExactlyOnceWith({path:{link_id:"link"},throwOnError:true}));
    expect(await screen.findByText("关联当前对话")).toBeTruthy();
  },
);
