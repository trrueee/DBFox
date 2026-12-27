import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ClockIcon } from "@/components/icons";
import { Button, Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "../../components/ui";
import { useToast } from "../../components/toastState";
import { piTasks, piTaskDecision } from "../../lib/api/generated/sdk.gen";
import type { ContinuingTaskView as Task, TaskDecision } from "../../lib/api/generated/types.gen";
import { selectActiveConversationId, useWorkspaceStore } from "../../stores/workspaceStore";
import { useConversationStore } from "../../stores/conversationStore";
import "./work.css";

const status = {proposed:"待确认", scheduled:"等待触发", running:"处理中", paused:"已暂停", blocked:"需要处理", completed:"已完成"};
type Action = TaskDecision["action"];
function schedule(task: Task) {
  const {plan, due} = task;
  const cadence = {once:"单次",daily:"每天",weekly:"每周",monthly:"每月",interval:"每 "+plan.minutes+" 分钟"}[plan.repeat ?? "once"];
  const dates = [cadence];
  if (due && task.status === "scheduled") dates.push("下次 "+new Date(due*1000).toLocaleString());
  else if (plan.start) dates.push("首次 "+new Date(plan.start).toLocaleString());
  else if (task.status === "proposed") dates.push("确认后 "+plan.delay_minutes+" 分钟");
  if (plan.until) dates.push("截止 "+new Date(plan.until).toLocaleString());
  if (plan.watch_files) dates.push("文本内容或列式文件版本变化");
  if (plan.folder != null) dates.push("目录文件名变化 · "+(plan.folder || "项目根目录"));
  return dates.join(" · ");
}

export function ContinuingWork() {
  const [open,setOpen] = useState(false);
  const [busy,setBusy] = useState(false);
  const { toast } = useToast();
  const seen = useRef(new Map<string,string>());
  const {data,refetch,isError} = useQuery({
    queryKey:["pi","continuing"],
    queryFn:async ({signal}) => (await piTasks({signal,throwOnError:true})).data,
    refetchInterval:open ? 3000 : 12000, refetchIntervalInBackground:true, retry:false,
  });
  useEffect(() => {
    if (!data) return;
    const notices = new Map(data.filter(t=>t.notice).map(t=>[t.id,t.notice+"|"+t.notified_run]));
    if (!open && [...notices].some(([id,value])=>seen.current.get(id)!==value))
      toast("持续任务有新进展，点击标题栏的「持续任务」查看。","info");
    seen.current = notices;
  },[data,open,toast]);
  const active = useWorkspaceStore(selectActiveConversationId);
  const followed = useRef(new Map<string,string>());
  useEffect(() => {
    // A scheduled run may start with no existing SSE subscription.
    if (!active || !data) return;
    const changed = data.filter(t => t.session===active && t.run && followed.current.get(t.id)!==t.run);
    if (!changed.length) return;
    for (const t of changed) followed.current.set(t.id,t.run!);
    void useConversationStore.getState().openConversation(active).catch(() => {
      for (const t of changed) followed.current.delete(t.id);
    });
  },[active,data]);
  const count = data?.filter(t=>t.notice).length ?? 0;
  async function decide(task: Task,action: Action) {
    if (busy) return;
    setBusy(true);
    try {
      await piTaskDecision({path:{task_id:task.id},body:{revision:task.revision,action},throwOnError:true});
    } catch { toast("无法确认操作。请检查原对话是否完成、任务状态和资源授权。","error"); }
    finally { await refetch(); setBusy(false); }
  }
  async function visit(t: Task, edit=false) {
    try {
      await useConversationStore.getState().openConversation(t.session);
      const store = useWorkspaceStore.getState();
      store.setActiveProject(t.project);
      store.openConversationCenter(t.session);
      if (edit) {
        const draft = useWorkspaceStore.getState().workbenchByConversation[t.session]?.draftInput;
        store.setDraftInput([draft, "请调整持续任务「"+t.plan.goal+"」（"+t.id+"）："].filter(Boolean).join("\n"));
      }
      setOpen(false);
      if (t.notice && t.status !== "proposed") void decide(t,"ack");
    } catch { toast("暂时无法打开任务对话。","error"); }
  }
  return <>
    <Button variant="ghost" size="sm" title="持续任务" aria-haspopup="dialog" onClick={()=>{setOpen(true); void refetch();}}>
      <ClockIcon size={16} aria-hidden="true" /><span>持续任务</span>{count>0 && <strong aria-live="polite">{count}</strong>}
    </Button>
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>持续任务</DialogTitle>
          <DialogDescription>在对话里说明目标和时间，在这里确认。按本机时间执行，退出或休眠期间不运行，恢复后合并错过的触发。</DialogDescription>
        </DialogHeader>
        <div className="work-list">
          {isError ? <p role="alert">暂时无法读取任务，连接恢复后自动刷新。</p> : !data ? <p>正在读取…</p> :
            !data.length && <p>暂无任务。可以在对话中要求定时继续分析，或在数据满足条件后再处理。</p>}
          {data?.map(t=>{
            const start = ["paused","proposed","blocked"].includes(t.status);
            return <article key={t.id}>
              <small>{t.project_name} · {t.waiting==="waiting_input"?"等待回复":t.waiting==="waiting_approval"?"等待审批":status[t.status]} · {schedule(t)}</small>
              <h3>{t.plan.goal}</h3>
              {start && t.origin_status!=="completed" ?
                <p>{!t.origin_status || ["cancelled","failed"].includes(t.origin_status)?"原请求未成功，请重新安排。":"原对话完成后可启用。"}</p> :
                (t.notice || t.summary) && <p>{t.notice ?? t.summary}</p>}
              {t.review && <div role="alert"><p>确认后，以下只读查询可按该计划重复执行，直至停止或授权失效。</p><pre>{t.review}</pre></div>}
              {t.handoff && <details><summary>上次工作交接</summary><pre>{t.handoff}</pre></details>}
              <details open={start || undefined}>
                <summary>后台读取范围 · {t.model}</summary>
                <p>沿用原会话和以下授权资源，可能产生模型费用。不运行本机命令。{t.plan.notify==="always"?"每次完成通知。":"重要发现及需要处理时通知。"}</p>
                {t.resources.map(([kind,id,version])=><small key={kind+id}>{kind} · {id} · {version}</small>)}
                {t.plan.files?.map(path=><small key={path}>允许读取项目文本 · {path}</small>)}
                {Object.entries(t.plan.projections ?? {}).map(([path, fields])=>
                  <small key={path}>允许分页读取 · {path} · {JSON.stringify(fields)}</small>)}
                {t.plan.check && <><p>每次先检查 {t.plan.check.database}，条件成立才启动模型。</p><pre>{t.plan.check.sql}</pre></>}
              </details>
              <div>
                {start && <Button size="sm" disabled={busy || t.origin_status!=="completed"} onClick={()=>decide(t,"start")}>{t.review?"批准查询并恢复":t.status==="proposed"?"确认并启用":"确认恢复"}</Button>}
                {["scheduled","running"].includes(t.status) && <Button size="sm" variant="outline" disabled={busy} onClick={()=>decide(t,"pause")}>暂停</Button>}
                <Button size="sm" variant="ghost" onClick={()=>visit(t)}>查看对话与成果</Button>
                {t.status!=="running" && <Button size="sm" variant="ghost" onClick={()=>visit(t,true)}>调整</Button>}
                {t.status!=="completed" && <Button size="sm" variant="ghost" disabled={busy} onClick={()=>decide(t,"cancel")}>停止任务</Button>}
              </div>
            </article>;
          })}
        </div>
      </DialogContent>
    </Dialog>
  </>;
}
