import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Button, Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "../../../components/ui";
import { piConfirmation, piDecide } from "../../../lib/api/generated/sdk.gen";
import { PreviewRun } from "../../generatedUi/PreviewRun";

export function PiConfirmDialog({ runId }: { runId: string }) {
  const [sending, setSending] = useState(false);
  const [failedId, setFailedId] = useState<string>();
  const [previewId, setPreviewId] = useState<string>();
  const { data, refetch } = useQuery({
    queryKey: ["pi", "confirm", runId],
    queryFn: async ({ signal }) => (await piConfirmation({
      path: { run_id: runId }, signal, throwOnError: true,
    })).data,
    refetchInterval: 1000,
    gcTime: 0,
    retry: false,
  });
  if (!data) return null;
  const preview = data.preview;
  const failed = failedId === data.id;
  const running = preview && previewId === data.id;
  const decide = async (accepted: boolean, observation?: string) => {
    if (sending) return;
    setSending(true);
    setFailedId(undefined);
    try {
      await piDecide({
        path: { run_id: runId, prompt_id: data.id },
        body: { accepted, observation }, throwOnError: true,
      });
    } catch {
      setFailedId(data.id);
    } finally {
      await refetch();
      setSending(false);
    }
  };
  return (
    <Dialog open onOpenChange={open => { if (!open) void decide(false); }}>
      <DialogContent key={data.id}>
        <DialogHeader>
          <DialogTitle>{data.title}</DialogTitle>
          <DialogDescription>{preview
            ? "仅运行隔离副本，不读取当前页面或数据库。页面文字、选项及其值、应用提供的选择说明、布局和错误摘要将发给当前模型。请勿批准含敏感信息的文件。"
            : "请核对本次操作。本机命令可以访问项目以外的文件和网络。"}</DialogDescription>
        </DialogHeader>
        <pre className="pi-confirm-content" dir="ltr">{data.message}
          {preview?.fixtures && "\n仅使用以下模拟结果，不运行查询或读取绑定文件\n" + preview.fixtures}
          {preview && "\n" + preview.width + " px · " + (preview.actions.map(action =>
            action.target + (action.value == null ? "" : " → " + action.value) +
            (action.expect_text ? "，应显示「" + action.expect_text + "」" : "")).join("、") || "仅观察")}</pre>
        {running && !failed && !sending && <PreviewRun key={data.id} request={preview}
          finish={report => void decide(true, report)}/>}
        {failed && <p role="alert">未能确认操作，请检查连接或取消当前任务。</p>}
        <DialogFooter>
          <Button autoFocus variant="ghost" disabled={sending} onClick={() => void decide(false)}>{running ? "取消试运行" : "拒绝"}</Button>
          {!running && <Button disabled={sending} onClick={() => preview ? setPreviewId(data.id) : void decide(true)}>
            {preview ? "试运行并反馈" : "仅允许本次"}</Button>}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
