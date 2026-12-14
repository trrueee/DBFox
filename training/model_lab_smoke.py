"""Build a tiny random Qwen architecture and exercise local LoRA/paired evaluation on CPU.

The result is a plumbing receipt, not learned research performance. Requires the
reviewed local Qwen tokenizer snapshot; no model weight download or service.
"""
from __future__ import annotations

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from .audit import audit, read_rows
from .export import write_json
from .model_lab import offline, prepare, run


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dataset", type=Path, required=True)
    p.add_argument("--manifest-sha256", required=True)
    p.add_argument("--local-tokenizer", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    if a.out.exists() or not a.local_tokenizer.is_dir():
        raise ValueError("Require a new output and an existing tokenizer directory")
    offline()
    import torch
    from transformers import AutoTokenizer, Qwen2Config, Qwen2ForCausalLM
    seed = 20261214
    torch.manual_seed(seed)
    torch.set_num_threads(2)
    source = AutoTokenizer.from_pretrained(str(a.local_tokenizer.resolve()), local_files_only=True,
                                          trust_remote_code=False)
    if not source.is_fast:
        raise ValueError("Smoke requires the fast Qwen tokenizer")
    audit(a.dataset, a.manifest_sha256)
    counts, _ = prepare(a.dataset, a.manifest_sha256, source, 8192)
    references = read_rows(a.dataset / "train" / "sft.jsonl")
    train_text = (source.apply_chat_template(row["prompt"] + row["completion"], tools=row["tools"],
                                            tokenize=False, add_generation_prompt=False)
                  for row in references)
    toy = source.train_new_from_iterator(train_text, 2048)
    if toy.eos_token_id is None or toy.chat_template != source.chat_template:
        raise ValueError("The smoke tokenizer did not preserve Qwen chat contract")
    if toy.pad_token_id is None:
        toy.pad_token = toy.eos_token
    a.out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="tiny-model-", dir=a.out.parent) as temp:
        root = Path(temp)
        base = root / "base"
        base.mkdir()
        toy.save_pretrained(base)
        tiny = Qwen2ForCausalLM(Qwen2Config(
            vocab_size=len(toy), hidden_size=16, intermediate_size=32, num_hidden_layers=1,
            num_attention_heads=2, num_key_value_heads=2, max_position_embeddings=8192,
            tie_word_embeddings=True, eos_token_id=toy.eos_token_id, pad_token_id=toy.pad_token_id,
        ))
        tiny.save_pretrained(base, safe_serialization=True)
        common = dict(dataset=a.dataset, manifest_sha256=a.manifest_sha256, base=base, seed=seed,
                      context=8192, device="cpu")
        out = root / "result"
        out.mkdir()
        run(argparse.Namespace(**common, command="train", steps=2, grad_accum=1, bf16=False, out=out/"fit"))
        run(argparse.Namespace(**common, command="evaluate", train_run=out/"fit", new_tokens=8, out=out/"eval"))
        write_json(out/"SMOKE.json", {"kind": "random local micro-model plumbing only",
                   "trained_steps": 2, "greedy_evaluation_token_cap": 8,
                   "original_tokenizer_roundtrip": counts, "product_or_base_model_performance": False})
        out.rename(a.out)


if __name__ == "__main__":
    main()
