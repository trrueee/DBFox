import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Button, Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "../../../components/ui";
import { piConfirmation, piDecide } from "../../../lib/api/generated/sdk.gen";

export function PiConfirmDialog({ runId }: { runId: string }) {
  const [sending, setSending] = useState(false);
  const [failed, setFailed] = useState(false);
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
  const decide = async (accepted: boolean) => {
    if (sending) return;
    setSending(true);
    setFailed(false);
    try {
      await piDecide({
        path: { run_id: runId, prompt_id: data.id },
        body: { accepted }, throwOnError: true,
      });
    } catch {
      setFailed(true);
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
          <DialogDescription>请核对本次操作。本机命令可以访问项目以外的文件和网络。</DialogDescription>
        </DialogHeader>
        <pre className="pi-confirm-content" dir="ltr">{data.message}</pre>
        {failed && <p role="alert">未能确认操作，请检查连接或取消当前任务。</p>}
        <DialogFooter>
          <Button autoFocus variant="ghost" disabled={sending} onClick={() => void decide(false)}>拒绝</Button>
          <Button disabled={sending} onClick={() => void decide(true)}>仅允许本次</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
