"""Local Qwen2.5 Chat inference and supervised PEFT on verified Pi conversations."""

import argparse
import json
from pathlib import Path
import re
import sys
import time

import torch
from transformers import AutoModelForCausalLM, AutoTokenizer, set_seed
from peft import PeftModel


def render(tok, body, target=None):
    msgs = []
    for m in body["messages"] + ([target] if target else []):
        msg = dict(m)
        if isinstance(msg["content"], list):
            if any(x["type"] != "text" for x in msg["content"]):
                raise ValueError("Text study only")
            msg["content"] = "\n".join(x["text"] for x in msg["content"])
        if msg.get("tool_calls"):
            msg["tool_calls"] = [
                dict(type="function", function=dict(name=f["name"], arguments=json.loads(f["arguments"])))
                for f in (x["function"] for x in msg["tool_calls"])
            ]
        msgs.append(msg)
    return tok.apply_chat_template(
        msgs, tools=body["tools"], add_generation_prompt=target is None, tokenize=False
    )


def decode(raw):
    message = dict(role="assistant", content=raw)
    parts = re.split(r"<tool_call>(.*?)</tool_call>", raw, flags=re.S)
    if len(parts) == 1 or any("<tool_call>" in x or "</tool_call>" in x for x in parts):
        return message
    calls = []
    try:
        for payload in parts[1::2]:
            obj = json.loads(payload)
            if not isinstance(obj["name"], str) or not isinstance(obj["arguments"], dict):
                return message
            calls.append(
                dict(
                    type="function",
                    function=dict(name=obj["name"], arguments=json.dumps(obj["arguments"])),
                )
            )
    except (ValueError, TypeError, KeyError):
        return message
    return dict(role="assistant", content="".join(parts[::2]).strip() or None, tool_calls=calls)


@torch.inference_mode()
def predict(tok, model, interactive=False):
    model.eval()
    for line in sys.stdin:
        start = time.monotonic()
        body = json.loads(line)
        data = tok(render(tok, body), add_special_tokens=False, return_tensors="pt").to("cuda")
        n = data.input_ids.shape[1]
        remaining = model.config.max_position_embeddings - n
        budget = (
            min(remaining, body.get("max_completion_tokens") or body.get("max_tokens") or remaining)
            if interactive
            else 192
        )
        if budget <= 0 or budget > remaining:
            raise ValueError("Context overflow")
        out = model.generate(
            **data, max_new_tokens=budget, do_sample=False, pad_token_id=tok.pad_token_id
        )[0, n:].tolist()
        raw = tok.decode(out, skip_special_tokens=False).removesuffix(tok.eos_token)
        result = dict(
            message=decode(raw),
            raw=raw,
            input_tokens=n,
            generated_tokens=len(out),
            seconds=time.monotonic() - start,
            peak_bytes=torch.cuda.max_memory_allocated(),
        )
        print(json.dumps(result), flush=True)


def fit(tok, model, args):
    from peft import LoraConfig, get_peft_model
    from hashlib import sha256
    import random

    args.adapter.mkdir(exist_ok=False)
    start = time.monotonic()
    groups = {}
    for line in args.data.read_text(encoding="utf8").splitlines():
        step = json.loads(line)
        groups.setdefault(step["source"], []).append(step)
    cases = []
    for group in groups.values():
        full = []
        positions = []
        answer_positions = []
        for step in group:
            prefix = tok.encode(render(tok, step), add_special_tokens=False)
            complete = tok.encode(
                render(tok, step, step["target"]).rstrip("\n"), add_special_tokens=False
            )
            if complete[: len(prefix)] != prefix or complete[-1] != tok.eos_token_id:
                raise ValueError("Invalid template alignment")
            if prefix[: len(full)] != full and full:
                cases.append((full, positions, answer_positions))
                positions = []
                answer_positions = []
            if not step["target"].get("tool_calls"):
                answer_positions.extend(
                    range(len(positions), len(positions) + len(complete) - len(prefix))
                )
            positions.extend(range(len(prefix), len(complete)))
            full = complete
        cases.append((full, positions, answer_positions))
    print("lengths", [(len(x), len(y)) for x, y, _ in cases], flush=True)
    modules = ["q_proj", "k_proj", "v_proj", "o_proj"]
    if args.boundary:
        modules.append("lm_head")
    config = LoraConfig(
        r=8, lora_alpha=16, target_modules=modules, task_type="CAUSAL_LM", lora_dropout=0.0
    )
    model = (
        PeftModel.from_pretrained(model, args.resume, is_trainable=True)
        if args.resume
        else get_peft_model(model, config)
    )
    if set(model.peft_config["default"].target_modules) != set(modules):
        raise ValueError("Adapter target mismatch")
    model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
    model.train()
    params = [p for p in model.parameters() if p.requires_grad]
    lr = 0.00015 if args.resume else 0.0003
    opt = torch.optim.AdamW(params, lr=lr)

    def norm():
        return (
            sum(
                p.detach().float().square().sum()
                for name, p in model.named_parameters()
                if "lora_B" in name
            )
            .sqrt()
            .item()
        )

    initial = norm()
    losses = []
    for epoch in range(args.epochs):
        random.shuffle(cases)
        for tokens, positions, answers in cases:
            ids = torch.tensor([tokens], device="cuda")
            indices = torch.tensor(positions, device="cuda")
            opt.zero_grad(set_to_none=True)
            logits = model(input_ids=ids, use_cache=False, logits_to_keep=indices - 1).logits[0]
            labels = ids[0, indices]
            terms = torch.nn.functional.cross_entropy(logits.float(), labels, reduction="none")
            weights = torch.ones_like(terms)
            if args.boundary:
                for tag in ("<tool_call>", "</tool_call>"):
                    weights[labels == tok.convert_tokens_to_ids(tag)] = 12
            if answers:
                weights[answers] *= args.answer_weight
            loss = (terms * weights).sum() / weights.sum()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(params, 1.0, error_if_nonfinite=True)
            opt.step()
            losses.append(loss.item())
            print(
                len(losses),
                round(losses[-1], 4),
                torch.cuda.max_memory_allocated(),
                round(time.monotonic() - start, 2),
                flush=True,
            )
            del logits, loss
    final = norm()
    if initial == final or not final > 0:
        raise ValueError("Missing update")
    model.save_pretrained(args.adapter, safe_serialization=True, save_embedding_layers=False)
    result = dict(
        seed=260811,
        lr=lr,
        parent=(
            sha256((args.resume / "adapter_model.safetensors").read_bytes()).hexdigest()
            if args.resume
            else None
        ),
        trainable=sum(p.numel() for p in params),
        initial=initial,
        final=final,
        cases=len(cases),
        boundary=args.boundary,
        supervised_per_epoch=sum(len(y) for _, y, _ in cases),
        answer_tokens_per_epoch=sum(len(a) for _, _, a in cases),
        answer_weight=args.answer_weight,
        epochs=args.epochs,
        losses=losses,
        peak_bytes=torch.cuda.max_memory_allocated(),
        seconds=time.monotonic() - start,
        data_sha256=sha256(args.data.read_bytes()).hexdigest(),
        adapter_sha256=sha256((args.adapter / "adapter_model.safetensors").read_bytes()).hexdigest(),
    )
    (args.adapter / "study.json").write_text(json.dumps(result, indent=2))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=["predict", "fit"])
    p.add_argument("--base", type=Path, required=True)
    p.add_argument("--adapter", type=Path)
    p.add_argument("--data", type=Path)
    p.add_argument("--boundary", action="store_true")
    p.add_argument("--resume", type=Path)
    p.add_argument("--epochs", type=int, default=3)
    p.add_argument("--answer-weight", type=int, default=1)
    p.add_argument("--interactive", action="store_true")
    args = p.parse_args()
    if min(args.epochs, args.answer_weight) < 1:
        p.error("epochs and answer weight must be positive")
    torch.set_num_threads(2)
    set_seed(260811)
    tok = AutoTokenizer.from_pretrained(args.base, local_files_only=True)
    model = AutoModelForCausalLM.from_pretrained(
        args.base,
        torch_dtype=torch.bfloat16,
        attn_implementation="sdpa",
        local_files_only=True,
        low_cpu_mem_usage=True,
    ).to("cuda")
    if args.mode == "predict":
        if args.adapter:
            model = PeftModel.from_pretrained(model, args.adapter)
            if "lm_head" not in model.peft_config["default"].target_modules:
                model = model.merge_and_unload()
        predict(tok, model, args.interactive)
    else:
        fit(tok, model, args)


if __name__ == "__main__":
    main()
