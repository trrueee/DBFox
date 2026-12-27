"""Run local Qwen LoRA on UCI retail and replay predictions in the DBFox V2 data worker."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
import csv
from decimal import Decimal, InvalidOperation
from itertools import batched
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from .commerce_data import checked_data, sha, TABLES, GLOSSARY
from .export import write_json, write_rows
from .model_lab import encode_target, fit_adapter, load_base, snapshot_digest
from .qwen import tool_call


ROOT = Path(__file__).resolve().parent
DATA = ROOT.parent / "v2" / "data"
TOOL = {"type": "function", "function": {
    "name": "sql_validate",
    "description": "验证一条 DuckDB 只读 SQL。",
    "parameters": {"type": "object", "properties": {"sql": {"type": "string"}},
                   "required": ["sql"], "additionalProperties": False},
}}


def tasks(source):
    with (ROOT / f"{source}.tsv").open(encoding="utf8", newline="") as stream:
        return list(csv.reader(stream, delimiter="\t"))


def prompt(source, question, glossary):
    schema = "\n".join(f"{source}.{t} ({ddl})" for t, ddl in TABLES[source].items())
    if glossary:
        schema += "\n" + GLOSSARY[source]
    return [
        {"role": "system", "content": "只调用一次 sql_validate。用带来源前缀的表名写查询，结果为单个数值。"},
        {"role": "user", "content": f"{schema}\n{question}"},
    ]


def example(question, sql, glossary):
    target = {"name": "sql_validate", "arguments": {"sql": sql}}
    return {"tools": [TOOL], "prompt": prompt("retail", question, glossary),
            "completion": [{"role": "assistant", "tool_calls": [{"type": "function", "function": target}]}]}


@contextmanager
def workspace(dataset, world):
    source = "visits" if world == "slice" else world
    with TemporaryDirectory(dir=dataset.parent) as folder:
        shutil.copytree(dataset / world, Path(folder) / source)
        python = os.environ.get("DBFOX_PYTHON", sys.executable)
        with subprocess.Popen([python, "-X", "utf8", str(DATA / "worker.py")], cwd=folder,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf8") as child:
            def call(op, **args):
                child.stdin.write(json.dumps({"op": op, "args": args}) + "\n")
                child.stdin.flush()
                return json.loads(child.stdout.readline())
            try:
                add = call("source_add", path=source)
                if not add["ok"]:
                    raise ValueError(add["error"])
                yield call
            finally:
                child.stdin.close()
                if child.wait(timeout=15):
                    raise RuntimeError("V2 data worker failed")


def score(call, sql, expected):
    plan = call("sql_validate", sql=sql)
    if not plan["ok"]:
        return "validation_error"
    page = call("sql_execute_readonly", validation_artifact_id=plan["value"]["validation_artifact_id"])
    if not page["ok"]:
        return "execution_error"
    result = page["value"]
    if result["total"] != 1 or len(result["columns"]) != 1:
        return "wrong_shape"
    value = result["rows"][0][0]
    try:
        matches = type(value) in (int, float, str) and Decimal(str(value)) == expected
    except InvalidOperation:
        matches = False
    return "correct" if matches else "wrong_value"


def verify(dataset, world, reference):
    cases = tasks("visits" if world == "slice" else world)
    if sorted(x[0] for x in cases) != sorted(reference):
        raise ValueError("Each Python reference must have exactly one task")
    with workspace(dataset, world) as call:
        for key, _, sql in cases:
            outcome = score(call, sql, reference[key])
            if outcome != "correct":
                raise ValueError(f"Reference mismatch: {world}/{key}: {outcome}")
    return len(cases)


def provenance(args):
    return {"dataset_sha256": args.sources_sha256, "base": snapshot_digest(args.base),
            "worker": {p.name: sha(p) for p in DATA.glob("*.py")},
            "source": {name: sha(ROOT / name) for name in
                       ("commerce_lab.py", "model_lab.py", "qwen.py", "render.py", "commerce_data.py", "retail.tsv")}}


def train(args, references):
    import torch
    count = verify(args.dataset, "retail", references["retail"])
    tok, model = load_base(args.base)
    rows = [encode_target(example(question, sql, glossary), tok, 1024)
            for _, question, sql in tasks("retail") for glossary in (False, True)]
    metadata = provenance(args)
    gpu = args.device == "cuda"
    if gpu:
        model.to(dtype=torch.bfloat16)
        torch.cuda.reset_peak_memory_stats()
    # Qwen2.5-Coder-0.5B uses nearly identical embeddings for the two tool delimiters.
    tokens = [tok.convert_tokens_to_ids(s) for s in ("<tool_call>", "</tool_call>")]
    if None in tokens or tokens[0] == tokens[1]:
        raise ValueError("Expected a Qwen tokenizer with two distinct tool delimiters")
    with TemporaryDirectory(dir=args.out.parent) as temp:
        out = Path(temp) / "train"
        out.mkdir()
        stats = fit_adapter(model, rows, out, pad=tok.pad_token_id, seed=args.seed,
                            steps=args.epochs * len(rows), device=args.device, bf16=gpu,
                            trainable_tokens=tokens if args.train_delimiters else None)
        write_json(out / "train.json", {
            **metadata, **stats, "seed": args.seed, "epochs": args.epochs, "bf16": gpu,
            "hardware": torch.cuda.get_device_name() if gpu else "CPU",
            "tasks": count, "examples": len(rows), "adapter": snapshot_digest(out / "adapter"),
            "trainable_tokens": tokens if args.train_delimiters else [],
            "max_input_tokens": max(len(row["input_ids"]) for row in rows),
        })
        out.rename(args.out)
    print(json.dumps(stats))


def predict(model, tok, questions, glossary):
    import torch
    tok.padding_side = "left"
    for batch in batched(questions, 4):
        messages = [prompt("visits", q, glossary) for _, q in batch]
        inputs = tok.apply_chat_template(messages, tools=[TOOL], add_generation_prompt=True,
                                         padding=True, return_dict=True, return_tensors="pt").to(model.device)
        with torch.inference_mode():
            output = model.generate(**inputs, do_sample=False, max_new_tokens=96,
                                    pad_token_id=tok.pad_token_id, eos_token_id=tok.eos_token_id)
        for (key, _), tokens in zip(batch, output[:, inputs.input_ids.shape[1]:].tolist(), strict=True):
            if tok.eos_token_id in tokens:
                tokens = tokens[:tokens.index(tok.eos_token_id)]
            yield {"key": key, "response": tok.decode(tokens, skip_special_tokens=False)}


def replay(call, response, expected):
    action = tool_call(response)
    if not action or action["name"] != "sql_validate":
        return "invalid_call"
    arguments = action["arguments"]
    if set(arguments) != {"sql"} or not isinstance(arguments["sql"], str):
        return "invalid_call"
    return score(call, arguments["sql"], expected)


def evaluate(args, references):
    metadata = provenance(args)
    run = json.loads((args.train_run / "train.json").read_text(encoding="utf8"))
    adapter = args.train_run / "adapter"
    if (run["dataset_sha256"] != args.sources_sha256 or run["base"] != metadata["base"]
            or run["adapter"] != snapshot_digest(adapter) or run["source"] != metadata["source"]):
        raise ValueError("Training data, source code, model or adapter changed")
    for world in ("visits", "slice"):
        verify(args.dataset, world, references[world])
    questions = [(key, q) for key, q, _ in tasks("visits")]
    tok, model = load_base(args.base)
    if args.device == "cuda":
        model.bfloat16()
    model.to(args.device)
    rows, summary = [], {}
    for arm in ("base", "lora"):
        if arm == "lora":
            from peft import PeftModel
            model = PeftModel.from_pretrained(model, str(adapter.resolve()), local_files_only=True)
        model.eval()
        for glossary in (False, True):
            name = arm + ("+glossary" if glossary else "")
            print(f"Generating {name}", flush=True)
            rows.extend({"arm": name, **row} for row in predict(model, tok, questions, glossary))
    # Score each frozen prediction twice, without generation or feedback between executions.
    for world in ("visits", "slice"):
        with workspace(args.dataset, world) as call:
            for row in rows:
                row[world] = replay(call, row["response"], references[world][row["key"]])
    for arm in sorted({row["arm"] for row in rows}):
        group = [row for row in rows if row["arm"] == arm]
        summary[arm] = {"tasks": len(group), "full": Counter(row["visits"] for row in group),
                        "both_correct": sum(row["visits"] == row["slice"] == "correct" for row in group)}
    with TemporaryDirectory(dir=args.out.parent) as temp:
        out = Path(temp) / "eval"
        out.mkdir()
        write_rows(out / "predictions.jsonl", rows)
        write_json(out / "evaluation.json", {
            **metadata, "adapter": run["adapter"], "train_sha256": sha(args.train_run / "train.json"),
            "tasks_sha256": sha(ROOT / "visits.tsv"), "predictions_sha256": sha(out / "predictions.jsonl"),
            "device": args.device, "summary": summary,
        })
        out.rename(args.out)
    print(json.dumps(summary))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["verify", "train", "evaluate"])
    parser.add_argument("--dataset", required=True, type=Path)
    parser.add_argument("--sources-sha256", required=True)
    parser.add_argument("--base", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--train-run", type=Path)
    parser.add_argument("--epochs", type=int, default=2)
    parser.add_argument("--train-delimiters", action="store_true")
    parser.add_argument("--seed", type=int, default=20261215)
    parser.add_argument("--device", choices=["cuda", "cpu"], default="cuda")
    args = parser.parse_args()
    references = checked_data(args.dataset, args.sources_sha256)
    if args.command == "verify":
        print({w: verify(args.dataset, w, references[w]) for w in ("retail", "visits", "slice")})
        return
    if not args.base or not args.out or args.out.exists():
        parser.error("Require --base local model and --out new output directory")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    if args.command == "train":
        if not 1 <= args.epochs <= 20 or not 0 <= args.seed < 2**32:
            parser.error("Require 1–20 epochs and unsigned 32-bit seed")
        train(args, references)
    else:
        if not args.train_run:
            parser.error("Require --train-run")
        evaluate(args, references)


if __name__ == "__main__":
    main()
