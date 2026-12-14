"""Optional local handoff to a reviewed Hugging Face tokenizer; does not load weights or train."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from .audit import audit, check, read_rows
from .export import file_hash, write_json, write_rows


def render_one(example, tokenizer, max_tokens):
    # Render before Arrow batching: heterogeneous call arguments must not acquire null keys.
    def formatted(messages, generate):
        return tokenizer.apply_chat_template(
            messages, tools=example["tools"], tokenize=False, add_generation_prompt=generate, enable_thinking=False,
        )

    prompt = formatted(example["prompt"], True)
    transcript = formatted(example["prompt"] + example["completion"], False)
    check(transcript.startswith(prompt), "Chat template rewrites completion prefix; do not train")
    completion = transcript[len(prompt):]
    function = example["completion"][0]["tool_calls"][0]["function"]
    check(function["name"] in prompt and function["name"] in completion,
          "Template dropped tool declarations or target")
    for key, value in function["arguments"].items():
        encodings = ((value, json.dumps(value, ensure_ascii=False)[1:-1],
                      json.dumps(value, ensure_ascii=True)[1:-1]) if isinstance(value, str) else ())
        check(key in completion and (not encodings or any(v in completion for v in encodings)),
              "Template omitted or changed argument; inspect before training")
    before = tokenizer.encode(prompt, add_special_tokens=False)
    total = tokenizer.encode(transcript, add_special_tokens=False)
    check(total[:len(before)] == before and len(before) < len(total) <= max_tokens,
          "Token boundary mismatch or over budget; no silent truncation")
    return {"prompt": prompt, "completion": completion}, len(total)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--local-tokenizer", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--max-tokens", type=int, default=8192)
    args = parser.parse_args()
    audit(args.dataset, args.manifest_sha256)
    if args.out.exists() or not args.local_tokenizer.is_dir():
        raise ValueError("Require an existing reviewed local tokenizer and a new destination")
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    # Research dependencies are optional. Never install or download from this command.
    from transformers import AutoTokenizer
    tokenizer = AutoTokenizer.from_pretrained(
        str(args.local_tokenizer.resolve()), local_files_only=True, trust_remote_code=False,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    stats = {}
    with TemporaryDirectory(dir=args.out.parent) as tmp:
        result = Path(tmp) / "rendered"
        result.mkdir()
        for split in ("train", "validation"):
            data = read_rows(args.dataset / split / "sft.jsonl")
            rows, sizes = zip(*(render_one(item, tokenizer, args.max_tokens) for item in data), strict=True)
            target = result / f"{split}.jsonl"
            write_rows(target, rows)
            stats[split] = {"rows": len(rows), "max_tokens": max(sizes), "sha256": file_hash(target)}
        write_json(result / "render.json", {
            "dataset_sha256": args.manifest_sha256, "token_cap": args.max_tokens,
            "splits": stats, "trained": False, "template_needs_manual_review": True,
        })
        result.rename(args.out)
    print(json.dumps(stats))


if __name__ == "__main__":
    main()
