"""Local-only single-prompt Pi evaluation using the existing frozen tool/answer contracts."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from threading import Timer


def resolve_sdk(root: Path) -> Path:
    package = root.resolve() / "node_modules/@earendil-works/pi-coding-agent"
    metadata = json.loads((package / "package.json").read_text(encoding="utf-8"))
    entry = package / "dist/index.js"
    if metadata["version"] != "1.10.0" or not entry.is_file() or not shutil.which("node"):
        raise ValueError("Expected Node.js and @earendil-works/pi-coding-agent 1.10.0")
    return entry


def _turn(message, turn_id):
    from engine.agent.turn import ModelToolCall, ModelTurnResult, TurnAssistantMessage, TurnTermination

    calls, messages, items = [], [], []
    for part in message["content"]:
        index = len(items)
        if part["type"] == "toolCall":
            call = ModelToolCall(id=part["id"], name=part["name"], arguments=part["arguments"])
            calls.append(call)
            items.append(dict(type="function_call", call_id=call.id, name=call.name,
                              arguments=json.dumps(call.arguments, ensure_ascii=False)))
        elif part["type"] == "text":
            item_id = f"msg_{turn_id}_{index}"
            messages.append(TurnAssistantMessage(item_id=item_id, output_index=index,
                                                status="completed", text=part["text"]))
            items.append(dict(type="message", id=item_id, role="assistant", status="completed",
                              content=[dict(type="output_text", text=part["text"])]))
    usage = message["usage"]
    inputs = usage["input"] + usage.get("cacheRead", 0) + usage.get("cacheWrite", 0)
    return ModelTurnResult(
        turn_id=turn_id, messages=messages, tool_calls=calls, output_items=items,
        usage=dict(input_tokens=inputs, output_tokens=usage["output"], total_tokens=inputs + usage["output"]),
        termination=TurnTermination.INCOMPLETE if message["stopReason"] == "length" else TurnTermination.COMPLETED,
    )


def execute_pi(loop, lease, run_id, local_model, sdk, work_dir):
    from engine.agent.completion import CompletionKind
    from engine.agent.repositories.run import RunRepository
    from engine.agent.response import CompletionDisposition

    profile = local_model.require_profile()
    url = local_model.endpoint().api_base
    if not url.startswith("http://127.0.0.1:"):
        raise ValueError("Pi evaluation requires the managed loopback endpoint")
    state = loop._initialize_execution(lease=lease, run_id=run_id, lease_lost=None)
    prepared = loop._prepare_turn(lease, run_id)
    config = dict(url=url, model=profile.model_name, context=local_model.loaded_context or profile.context_length,
                  tokens=profile.output_token_limit or 8192, tools=prepared.provider_tools)
    for role, key in (("system", "system"), ("user", "prompt")):
        config[key] = "\n\n".join(m["content"] for m in prepared.messages if m.get("role") == role)
    if not config["prompt"]:
        raise ValueError("Expected a text prompt")
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "TEMP", "TMP", "COMSPEC",
    }}
    with tempfile.TemporaryDirectory(dir=work_dir) as cwd:
        env.update(PI_OFFLINE="1", PI_CODING_AGENT_DIR=cwd, USERPROFILE=cwd, HOME=cwd)
        with subprocess.Popen(
            [shutil.which("node"), str(Path(__file__).with_suffix(".mjs").resolve()), str(sdk)],
            cwd=cwd, env=env, text=True, encoding="utf-8", stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        ) as child:
            timer = Timer(850, child.kill)
            timer.start()
            try:
                print(json.dumps(config), file=child.stdin, flush=True)
                limit = loop.definition.limits.max_turns
                for number in range(1, limit + 1):
                    event = json.loads(child.stdout.readline())
                    if "message" not in event:
                        raise RuntimeError("Pi stopped before returning a model turn")
                    state.control.checkpoint()
                    result = _turn(event["message"], prepared.turn_id)
                    charge = state.control.charge_usage(result.usage, pricing=state.pricing)
                    with loop.session_factory() as db:
                        RunRepository(db).settle_turn(
                            lease=lease, turn_id=prepared.turn_id, result=result,
                            input_tokens=charge.input_tokens, output_tokens=charge.output_tokens,
                            total_tokens=charge.total_tokens, cost_usd=charge.cost_usd,
                        )
                        db.commit()
                    outputs = {}
                    if result.tool_calls:
                        if loop._dispatch_tool_calls(lease=lease, run_id=run_id, prepared=prepared,
                                                     result=result, state=state):
                            return
                        outputs = {c.id: state.transient_tool_outputs[c.id] for c in result.tool_calls}
                        with loop.session_factory() as db:
                            submitted = RunRepository(db).submitted_answer_for_turn(run_id, prepared.turn_id)
                        if submitted is not None:
                            result = submitted
                    feedback = None
                    if not result.tool_calls or result.submitted_answer is not None:
                        decision = loop.completion.evaluate(
                            context=loop._completion_context(run_id, context=None), model_result=result,
                            turn_count=number, max_turns=limit,
                        )
                        if decision.kind == CompletionKind.SYNTHESIZE:
                            if loop._complete(lease, run_id, result, disposition=CompletionDisposition.COMPLETE,
                                              limitation_codes=[], evidence_artifact_ids=decision.evidence_artifact_ids):
                                return
                        if decision.kind == CompletionKind.FAIL:
                            loop._fail(lease, run_id, "AGENT_INCOMPLETE", decision.reason)
                            return
                        loop._record_continuation(lease, run_id, decision, finalizing=state.finalizing)
                        if decision.kind == CompletionKind.REPAIR:
                            state.control.record_repair()
                        feedback = decision.reason
                    if loop._stop_if_stalled(lease, run_id, result, state=state, turn_count=number):
                        return
                    if number == limit:
                        break
                    if loop._should_enter_finalization(state, turn_count=number + 1):
                        loop._activate_finalization(lease, run_id, state, turns_remaining=limit-number,
                                                    reason="The Run reached its finalization reserve.")
                    prepared = loop._prepare_turn(lease, run_id, finalizing=state.finalizing,
                                                  tool_output_overrides=state.transient_tool_outputs)
                    reply = dict(outputs=outputs, tools=prepared.provider_tools, feedback=feedback,
                                 system="\n\n".join(m["content"] for m in prepared.messages
                                                    if m.get("role") == "system"))
                    print(json.dumps(reply), file=child.stdin, flush=True)
                loop._fail(lease, run_id, "AGENT_TURN_BUDGET", "分析已达到轮次上限。")
            finally:
                timer.cancel()
                if child.poll() is None:
                    child.kill()
                loop.tool_executor.release_scope(run_id)
                loop.live_stream.close_run(run_id)
