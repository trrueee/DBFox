"""Offline model-lab entry point: prepare qualified objectives, fit LoRA, compare adapters."""
from __future__ import annotations

import argparse
from collections import defaultdict
from hashlib import sha256
from importlib.metadata import version
import json
import math
import os
from pathlib import Path
import random
from tempfile import TemporaryDirectory
from time import monotonic

from .audit import audit, read_rows
from .export import file_hash, write_json, write_rows
from .render import render_one
from .scenarios import digest


TOOL_START = "<tool_call>"
TOOL_END = "</tool_call>"


def tool_call(text):
    """Strict Qwen-style JSON tool payload; do not try to execute predictions."""
    if text.count(TOOL_START) != 1 or text.count(TOOL_END) != 1:
        return None
    before, suffix = text.split(TOOL_START)
    payload, after = suffix.split(TOOL_END)
    if before.strip() or after.strip():
        return None
    def unique_keys(pairs):
        if len({key for key, _ in pairs}) != len(pairs):
            raise ValueError("Duplicate keys")
        return dict(pairs)
    def reject_constant(token):
        raise ValueError(f"Nonfinite literal: {token}")
    try:
        value = json.loads(payload, object_pairs_hook=unique_keys, parse_constant=reject_constant)
    except (ValueError, RecursionError):
        return None
    if (not isinstance(value, dict) or set(value) != {"name", "arguments"}
            or not isinstance(value["name"], str) or not isinstance(value["arguments"], dict)):
        return None
    return value


def collate(samples, pad, torch):
    """Left-aligned training sequences; loss only on assistant completion tokens."""
    size = max(len(sample["input_ids"]) for sample in samples)
    rows, targets, masks = [], [], []
    for sample in samples:
        length = len(sample["input_ids"])
        end = size - length
        rows.append(sample["input_ids"] + [pad] * end)
        targets.append(sample["labels"] + [-100] * end)
        masks.append([1] * length + [0] * end)
    return {"input_ids": torch.tensor(rows), "attention_mask": torch.tensor(masks),
            "labels": torch.tensor(targets)}


def encode_target(item, tokenizer, context):
    rendered, _ = render_one(item, tokenizer, context)
    wanted = item["completion"][0]["tool_calls"][0]["function"]
    # Tokenizer's true EOS is stripped here for decoding parity, never stripped from labels.
    suffix = rendered["completion"]
    if tokenizer.eos_token and suffix.rstrip().endswith(tokenizer.eos_token):
        suffix = suffix.rstrip()[:-len(tokenizer.eos_token)]
    if tool_call(suffix) != wanted:
        raise ValueError("Target cannot be round-tripped through Qwen tool-call template")
    source = tokenizer.encode(rendered["prompt"], add_special_tokens=False)
    full = tokenizer.encode(rendered["prompt"] + rendered["completion"], add_special_tokens=False)
    if not source or not len(source) < len(full) <= context or full[:len(source)] != source:
        raise ValueError("Empty objective, context overflow or tokenizer prefix drift")
    return {"input_ids": full, "labels": [-100] * len(source) + full[len(source):],
            "prefix": source, "target": wanted}


def score_step(wanted, response):
    action = tool_call(response)
    if action is None:
        return {"parse": False, "tool": False, "args_exact": False, "call_exact": False}
    same_tool = wanted["name"] == action["name"]
    try:
        args_exact = digest(wanted["arguments"]) == digest(action["arguments"])
    except (ValueError, RecursionError):
        args_exact = False
    return {"parse": True, "tool": same_tool, "args_exact": args_exact and same_tool,
            "call_exact": args_exact and same_tool}


def prepare(dataset, anchor, tokenizer, context):
    counts = audit(dataset, anchor)
    merged = {}
    for split in ("train", "validation"):
        records = read_rows(dataset / split / "sft.jsonl")
        index = read_rows(dataset / split / "index.jsonl")
        merged[split] = [(row, encode_target(item, tokenizer, context))
                         for row, item in zip(index, records, strict=True)]
    return counts, merged


def snapshot_digest(root, *, tokenizer_only=False):
    if not root.is_dir():
        raise ValueError("An existing local source directory is required")
    listing = {}
    for path in sorted(root.iterdir()):
        if not path.is_file() or path.name.startswith("."):
            continue
        if path.suffix in {".json", ".txt", ".model", ".jinja"} or (
                path.suffix == ".safetensors" and not tokenizer_only):
            with path.open("rb") as f:
                from hashlib import file_digest
                listing[path.name] = file_digest(f, "sha256").hexdigest()
    if not listing:
        raise ValueError("Cannot fingerprint an empty local snapshot")
    return {"sha256": digest(listing), "files": listing}


def offline():
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                      TOKENIZERS_PARALLELISM="false", WANDB_MODE="disabled",
                      HF_HUB_DISABLE_TELEMETRY="1")


def load_base(path):
    offline()
    from transformers import AutoModelForCausalLM, AutoTokenizer
    path = str(path.resolve())
    tok = AutoTokenizer.from_pretrained(path, local_files_only=True, trust_remote_code=False)
    if tok.eos_token_id is None:
        raise ValueError("Local tokenizer lacks EOS")
    if tok.pad_token_id is None:
        tok.pad_token = tok.eos_token
    model = AutoModelForCausalLM.from_pretrained(path, local_files_only=True, trust_remote_code=False,
                                                use_safetensors=True)
    return tok, model


def fit_adapter(base, rows, out, *, pad, seed, steps, device, bf16=False, grad_accum=1):
    import torch
    from peft import LoraConfig, get_peft_model
    from transformers import Trainer, TrainingArguments, set_seed
    set_seed(seed)
    model = get_peft_model(base, LoraConfig(task_type="CAUSAL_LM", r=8, lora_alpha=16,
                                          lora_dropout=0.0, target_modules="all-linear"))
    # Validation is held apart from fitting. No truncation, packing or repeated template application.
    class Examples(torch.utils.data.Dataset):
        def __init__(self, inputs):
            self.items = [{k: x[k] for k in ("input_ids", "labels")} for x in inputs]
        def __len__(self):
            return len(self.items)
        def __getitem__(self, index):
            return self.items[index]
    args = TrainingArguments(
        output_dir=str(out / "work"), use_cpu=device == "cpu", bf16=bf16, seed=seed, data_seed=seed,
        per_device_train_batch_size=1, gradient_accumulation_steps=grad_accum,
        max_steps=steps, learning_rate=1e-4, save_strategy="no", logging_steps=1,
        report_to=[], disable_tqdm=True, remove_unused_columns=False, dataloader_num_workers=0,
    )
    trainer = Trainer(model=model, args=args, train_dataset=Examples(rows),
                      data_collator=lambda samples: collate(samples, pad, torch))
    outcome = trainer.train()
    if not math.isfinite(outcome.training_loss):
        raise ValueError("Nonfinite training loss")
    model.save_pretrained(out / "adapter", safe_serialization=True)
    return {"steps": outcome.global_step, "training_loss": outcome.training_loss,
            "elapsed_seconds": outcome.metrics["train_runtime"],
            "parameters": sum(p.numel() for p in model.parameters()),
            "trainable_parameters": sum(p.numel() for p in model.parameters() if p.requires_grad),
            "peak_allocated_gpu_bytes": (torch.cuda.max_memory_allocated() if device == "cuda" else None),
            "framework_versions": {k: version(k) for k in ("torch", "transformers", "peft", "accelerate")}}


def generate_steps(model, items, tok, device, cap, arm):
    import torch
    model.eval()
    outputs = []
    with torch.inference_mode():
        for meta, item in items:
            x = torch.tensor([item["prefix"]], device=device)
            started = monotonic()
            pred = model.generate(input_ids=x, attention_mask=torch.ones_like(x), max_new_tokens=cap,
                                  do_sample=False, pad_token_id=tok.pad_token_id,
                                  eos_token_id=tok.eos_token_id)[0, x.shape[-1]:]
            tokens = pred.tolist()
            decoded = tok.decode(tokens, skip_special_tokens=False)
            if tok.eos_token and decoded.endswith(tok.eos_token):
                decoded = decoded[:-len(tok.eos_token)]
            outputs.append({"arm": arm, "case_id": meta["case_id"], "line": meta["line"],
                            "intent": meta["intent"], "schema": meta["schema"], "action": meta["action"],
                            "prefix_tokens": len(item["prefix"]), "generated_tokens": len(tokens),
                            "elapsed_ms": round((monotonic()-started) * 1000, 3),
                            "response": decoded, "score": score_step(item["target"], decoded)})
    return outputs


def aggregate(arms):
    arm_keys = [[(v["case_id"], v["line"], v["prefix_tokens"]) for v in rows] for rows in arms]
    if arm_keys[0] != arm_keys[1] or not arm_keys[0] or len(set(arm_keys[0])) != len(arm_keys[0]):
        raise ValueError("Evaluation is not paired or has duplicate steps")
    result = {}
    for rows in arms:
        by_action = defaultdict(list)
        by_task = defaultdict(list)
        for v in rows:
            by_action[v["action"]].append(v)
            by_task[v["case_id"]].append(v)
        result[rows[0]["arm"]] = {
            "steps": len(rows), "tasks": len(by_task),
            "per_action": {action: {"steps": len(vals), **{k: sum(v["score"][k] for v in vals)
                for k in ("parse", "tool", "args_exact", "call_exact")}} for action, vals in by_action.items()},
            "tasks_all_reference_steps_exact": sum(all(v["score"]["call_exact"] for v in vals)
                                                  for vals in by_task.values()),
            "generated_tokens": sum(v["generated_tokens"] for v in rows),
            "elapsed_ms": sum(v["elapsed_ms"] for v in rows),
        }
    return result


def run(args):
    basepath = args.base
    if args.out.exists() or not args.dataset.is_dir() or not basepath.is_dir():
        raise ValueError("Require a new output, an audited dataset and existing local model")
    if not 1 <= args.seed < 2**32 or not 128 <= args.context <= 32768:
        raise ValueError("Seed/context outside declared budget")
    offline()
    import torch
    if args.device == "cuda" and not torch.cuda.is_available():
        raise ValueError("CUDA not available; use approved compute or --device cpu")
    if getattr(args, "bf16", False) and (args.device != "cuda" or not torch.cuda.is_bf16_supported()):
        raise ValueError("BF16 training requires BF16-capable CUDA")
    base_snapshot = snapshot_digest(basepath)
    tok, model = load_base(basepath)
    if args.context > getattr(model.config, "max_position_embeddings", args.context):
        raise ValueError("Context budget exceeds model position limit")
    counts, data = prepare(args.dataset, args.manifest_sha256, tok, args.context)
    common = {"base": base_snapshot, "dataset_sha256": args.manifest_sha256, "seed": args.seed,
              "counts": counts, "context": args.context, "device": args.device,
              "source_sha256": sha256(Path(__file__).read_bytes()).hexdigest()}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="model-lab-", dir=args.out.parent) as temp:
        out = Path(temp) / "result"
        out.mkdir()
        if args.command == "train":
            if not 1 <= args.steps <= 10000 or not 1 <= args.grad_accum <= 32:
                raise ValueError("Require bounded steps and accumulation")
            rows = [item for _, item in data["train"]]
            random.Random(args.seed).shuffle(rows)
            if args.device == "cuda":
                torch.cuda.reset_peak_memory_stats()
            stats = fit_adapter(model, rows, out, pad=tok.pad_token_id, seed=args.seed, steps=args.steps,
                                device=args.device, bf16=args.bf16, grad_accum=args.grad_accum)
            write_json(out / "train.json", {**common, **stats, "objective": "completion-only LoRA",
                       "bf16": args.bf16, "gradient_accumulation": args.grad_accum,
                       "scope": "local supervised fitting; not product task success",
                       "adapter": snapshot_digest(out / "adapter")})
        else:
            from peft import PeftModel
            if not 1 <= args.new_tokens < args.context:
                raise ValueError("Completion budget must fit the declared context")
            candidates = data["validation"]
            if any(len(item["prefix"]) + args.new_tokens > args.context for _, item in candidates):
                raise ValueError("At least one whole prompt would exceed the declared budget")
            trained = json.loads((args.train_run / "train.json").read_text(encoding="utf-8"))
            adapter = args.train_run / "adapter"
            if (trained.get("base") != base_snapshot or trained.get("dataset_sha256") != args.manifest_sha256
                    or trained.get("adapter") != snapshot_digest(adapter)):
                raise ValueError("Adapter/base/dataset fingerprint mismatch")
            model.to(args.device)
            # Disable model-card sampling defaults for both arms.
            from transformers.generation import GenerationConfig
            model.generation_config = GenerationConfig()
            base_rows = generate_steps(model, candidates, tok, args.device, args.new_tokens, "base")
            adapted = PeftModel.from_pretrained(model, str(adapter), is_trainable=False)
            adapt_rows = generate_steps(adapted, candidates, tok, args.device, args.new_tokens, "adapter")
            summary = aggregate((base_rows, adapt_rows))
            write_rows(out / "predictions.jsonl", base_rows + adapt_rows)
            write_json(out / "evaluation.json", {**common, "new_token_cap": args.new_tokens,
                       "split": "revealed-validation", "greedy_repetitions": 1,
                       "scope": "reference prefix step prediction, not independent autonomous task evaluation",
                       "candidate_adapter": trained["adapter"], "arms": summary,
                       "predictions_sha256": file_hash(out / "predictions.jsonl")})
        out.rename(args.out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("train", "evaluate"):
        p = commands.add_parser(name)
        p.add_argument("--dataset", type=Path, required=True)
        p.add_argument("--manifest-sha256", required=True)
        p.add_argument("--base", type=Path, required=True)
        p.add_argument("--out", type=Path, required=True)
        p.add_argument("--context", type=int, default=8192)
        p.add_argument("--seed", type=int, default=20261214)
        p.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
        if name == "train":
            p.add_argument("--steps", type=int, default=12)
            p.add_argument("--grad-accum", type=int, default=1)
            p.add_argument("--bf16", action="store_true")
        else:
            p.add_argument("--train-run", type=Path, required=True)
            p.add_argument("--new-tokens", type=int, default=512)
    run(parser.parse_args())


if __name__ == "__main__":
    main()
