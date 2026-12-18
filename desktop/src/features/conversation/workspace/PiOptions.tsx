import { CheckIcon } from "@/components/icons";
import { Button, DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "../../../components/ui";
import type { ConversationRun, PiInputOptions } from "../../../types/conversation";
import { zConversationInputRequest } from "../../../lib/api/generated/zod.gen";

const levels = zConversationInputRequest.shape.thinking_level.unwrap().unwrap().options;

export function PiOptions({ value, onChange, disabled, runs = [] }: {
  value: PiInputOptions;
  onChange: (value: PiInputOptions) => void;
  disabled: boolean;
  runs?: ConversationRun[];
}) {
  const origins = runs.filter(run => run.status === "completed");
  const origin = origins.find(run => run.id === value.branch_from_run_id);
  const label = [value.thinking_level, origin && `分支 #${origin.session_sequence}`].filter(Boolean).join(" · ");
  return <DropdownMenu>
    <DropdownMenuTrigger asChild>
      <Button type="button" variant="ghost" size="sm" className="dbfox-composer__context"
        disabled={disabled} onClick={event => event.stopPropagation()}
        aria-label={`Pi 思考强度与分支，${label || "默认"}`}>{label || "Pi"}</Button>
    </DropdownMenuTrigger>
    <DropdownMenuContent align="end">
      {[undefined, ...levels].map(level => (
        <DropdownMenuItem key={level ?? "auto"} onSelect={() => onChange({ ...value, thinking_level: level })}>
          {value.thinking_level === level && <CheckIcon aria-hidden="true" />}
          思考强度 · {level ?? "默认"}
        </DropdownMenuItem>
      ))}
      {origins.length > 0 && <>
        <DropdownMenuSeparator />
        <DropdownMenuItem onSelect={() => onChange({ ...value, branch_from_run_id: undefined })}>
          {!origin && <CheckIcon aria-hidden="true" />}继续当前分支
        </DropdownMenuItem>
        {origins.map(run => (
          <DropdownMenuItem key={run.id} title={run.question}
            onSelect={() => onChange({ ...value, branch_from_run_id: run.id })}>
            {origin === run && <CheckIcon aria-hidden="true" />}
            从 #{run.session_sequence} 之后分支 · {run.question.slice(0, 24)}
          </DropdownMenuItem>
        ))}
      </>}
    </DropdownMenuContent>
  </DropdownMenu>;
}
