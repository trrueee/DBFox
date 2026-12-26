import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Button, Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, Input } from "../../components/ui";
import { useToast } from "../../components/toastState";
import { feishuLinks, feishuBind, feishuDisconnect, feishuPreview, piTasks } from "../../lib/api/generated/sdk.gen";
import type { OfficePreview, OfficeStatus } from "../../lib/api/generated/types.gen";
import { selectActiveConversationId, useWorkspaceStore } from "../../stores/workspaceStore";
import { useConversationStore } from "../../stores/conversationStore";
import "./feishu.css";

function Setup({ session, done }: { session: string; done: () => void }) {
  const [profile, setProfile] = useState("dbfox");
  const [account, setAccount] = useState<OfficePreview>();
  const [incoming, setIncoming] = useState(false);
  const [replies, setReplies] = useState(false);
  const [document, setDocument] = useState("");
  const [selected, setSelected] = useState<Record<string,number>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const tasks = useQuery({
    queryKey: ["pi","continuing"],
    queryFn: async ({signal}) => (await piTasks({ signal, throwOnError:true })).data,
    enabled: !!account, retry:false,
  });
  const eligible = tasks.data?.filter(t=>t.session===session && t.status==="scheduled") ?? [];
  async function submit() {
    setBusy(true);
    setError("");
    try {
      if (!account) {
        setAccount((await feishuPreview({body:{session,profile},throwOnError:true})).data);
      } else {
        await feishuBind({body:{
          session, profile, fingerprint:account.fingerprint, incoming, replies:incoming && replies,
          document:incoming ? document.trim() : "", tasks:selected,
        },throwOnError:true});
        done();
      }
    } catch {
      setError(account ? "绑定未确认。请检查应用是否已绑定、机器人权限和任务版本，重新核对后再试。"
        : "未能识别账号。请先完成一次项目对话，检查 CLI 版本、配置名和登录状态。");
      setAccount(undefined);
      setSelected({});
    } finally { setBusy(false); }
  }
  return <section>
    <h3>关联当前对话</h3>
    <details><summary>首次使用 · 配置官方 CLI</summary>
      <p>安装 @larksuite/cli@1.0.101。用官方 CLI 创建命名配置并按需登录。应用密钥只在官方工具中输入。</p>
      <code>lark-cli config init --new --name dbfox</code>
      <code>lark-cli --profile dbfox auth login --scope docx:document:readonly</code>
      <p>双向沟通需为同一应用开启机器人、私聊收发权限和长连接消息事件。一个应用只绑定一个对话。</p>
    </details>
    <label>CLI 配置名<Input value={profile} disabled={busy} onChange={e=>{
      setProfile(e.target.value); setAccount(undefined); setSelected({});
    }} /></label>
    {account && <>
      <p>本机授权身份 · {account.peer}<br/>应用 · {account.app}</p>
      <p>前台以本人身份操作，逐次确认读取、修改或外发。资料会进入当前模型和对话历史。</p>
      <label><input type="checkbox" checked={incoming} onChange={e=>setIncoming(e.target.checked)} />
        接收本人发给机器人的私聊，允许调用 {account.model} 和读取当前对话的项目数据，可能产生费用</label>
      {incoming && <>
        <details open><summary>会话历史与数据范围</summary>
          {account.resources.map(row=><small key={row.join("/")}>{row.join(" · ")}</small>)}
          <p>后台不启用本机命令和项目文件工具。发送 /status 查对话进度，/tasks 查已绑定任务的状态和下次时间。默认只回复状态。</p>
        </details>
        <label><input type="checkbox" checked={replies} onChange={e=>setReplies(e.target.checked)} />
          允许自动将私聊分析答复和澄清问题发给本人，可能包含项目数据</label>
        <label>可选 · 授权后台读取这一篇 docx 和评论，并在机器人收到本人评论通知时继续
          <Input placeholder="文档 ID，不填则不监听" value={document} onChange={e=>setDocument(e.target.value)}/>
        </label>
      </>}
      {eligible.length>0 && <fieldset><legend>允许机器人自动向本人发送以下任务的通知与摘要</legend>
        {eligible.map(t=><label key={t.id}><input type="checkbox" checked={selected[t.id]===t.revision}
          onChange={e=>{
            const next={...selected};
            if(e.target.checked) next[t.id]=t.revision;
            else delete next[t.id];
            setSelected(next);
          }}/>{t.plan.goal}</label>)}
      </fieldset>}
    </>}
    {error && <p role="alert">{error}</p>}
    <Button size="sm" disabled={busy || !profile} onClick={()=>void submit()}>
      {busy ? "正在核对…" : account ? "确认授权并关联" : "核对本机身份"}
    </Button>
  </section>;
}

export function Feishu() {
  const [open,setOpen] = useState(false);
  const active = useWorkspaceStore(selectActiveConversationId);
  const {toast} = useToast();
  const {data,refetch,isError} = useQuery({
    queryKey:["feishu","links"],
    queryFn:async ({signal})=>(await feishuLinks({signal,throwOnError:true})).data,
    refetchInterval:open ? 4000 : 15000, refetchIntervalInBackground:true, retry:false,
  });
  const followed = useRef("");
  const latest = data?.find(link=>link.session===active)?.last_run;
  useEffect(()=>{
    if (!latest || !active || followed.current===latest) return;
    followed.current=latest;
    void useConversationStore.getState().openConversation(active).catch(()=>{followed.current="";});
  },[latest,active]);
  async function visit(link:OfficeStatus) {
    try {
      await useConversationStore.getState().openConversation(link.session);
      const store=useWorkspaceStore.getState();
      store.setActiveProject(link.project);
      store.openConversationCenter(link.session);
      setOpen(false);
    } catch { toast("无法打开关联对话。","error"); }
  }
  async function disconnect(link:OfficeStatus) {
    try {
      await feishuDisconnect({path:{link_id:link.id},throwOnError:true});
    } catch { toast("未确认断开，请核对连接状态。","error"); }
    await refetch();
  }
  return <>
    <Button size="sm" variant="ghost" onClick={()=>setOpen(true)}>
      飞书{data?.some(t=>t.issue || t.uncertain) ? " · 需处理" : ""}
    </Button>
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>飞书协作</DialogTitle>
          <DialogDescription>将项目对话与本人的飞书账号关联。后台收发仅在 DBFox 运行期间可用。</DialogDescription>
        </DialogHeader>
        <div className="office-panel">
          {isError && <p role="alert">暂时无法读取授权状态。</p>}
          {data?.map(link=><section key={link.id}>
            <h3>{link.title}</h3>
            <small>{link.profile} · {link.app} · {link.peer}</small>
            <p>{link.incoming ? link.listening ? "私聊监听已就绪" : "正在连接私聊" : "已关联 · 未开启私聊"}
              {link.replies && " · 自动回复正文"} · {link.tasks.length} 项通知</p>
            {link.document && <p>{link.comments?"评论监听已就绪":"正在连接评论"} · {link.document}</p>}
            {link.issue && <p role="alert">授权或事件接收异常。请检查 CLI、应用权限及项目资源，必要时重新关联。</p>}
            {link.uncertain && <p role="alert">有消息未确认送达，请检查飞书。不会自动重发。</p>}
            {link.last_delivery==="sent" && <small>最近消息已发送</small>}
            <Button variant="outline" size="sm" onClick={()=>void visit(link)}>打开工作对话</Button>
            <Button variant="ghost" size="sm" onClick={()=>void disconnect(link)}>断开并撤销关联</Button>
          </section>)}
          {data && !active && <p>请先打开要关联的项目对话。</p>}
          {data && active && !data.some(t=>t.session===active) &&
            <Setup key={active} session={active} done={()=>void refetch()}/>}
          {!!data?.length && <small>调整范围请断开后重新关联。历史对话保留。彻底退出账号请在官方 CLI 撤销授权。</small>}
        </div>
      </DialogContent>
    </Dialog>
  </>;
}
