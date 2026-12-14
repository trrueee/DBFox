"""Train/validation split, contamination ledger, per-action completion targets and audit records."""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unicodedata

from verification.bench.capabilities.dbfox_data.agent.schema import DatasetManifest
from .scenarios import Task, canonical, collection, digest


ROOT = Path(__file__).resolve().parents[1]
BOUNDARIES = (
    "engine/pi_host/package-lock.json", "engine/pi_host/bridge.py", "engine/pi_host/host.mjs",
    "dlcs/dbfox_data/backend/catalog_tools.py", "dlcs/dbfox_data/backend/tools.py",
    "verification/bench/capabilities/dbfox_data/agent/schema.py",
    "verification/bench/capabilities/dbfox_data/agent/scoring.py",
    "verification/testkit/pi_chat_smoke.py",
)


def file_hash(path):
    return sha256(path.read_bytes()).hexdigest()


def template(text: str) -> str:
    # Near-duplicate safeguard for dates, fixture tags, numbers and whitespace, not semantic clustering.
    text = unicodedata.normalize("NFKC", text).casefold()
    text = re.sub(r"_[a-f0-9]{5}\b", "_tag", text)
    return re.sub(r"\s+", "", re.sub(r"\d+", "#", text))


def ledger(tasks):
    # No answers or raw inputs needed by an external holdout custodian.
    fields = ("schema_family", "intent_family", "scenario", "schema", "question", "query")
    result = {split: {field: set() for field in fields} for split in ("train", "validation")}
    questions = set()
    for task in tasks:
        if task.question in questions:
            raise ValueError("Repeated question")
        questions.add(task.question)
        values = (task.schema_family, task.intent_family, task.scenario,
                  template(canonical(task.schema)), template(task.question), template(task.sql))
        for field, value in zip(fields, values, strict=True):
            result[task.split][field].add(digest(value))
    for field in fields:
        if not result["train"][field] or not result["validation"][field]:
            raise ValueError("Empty split")
        if result["train"][field] & result["validation"][field]:
            raise ValueError(f"Train/validation overlap: {field}")
    return {s: {k: sorted(v) for k, v in data.items()} for s, data in result.items()}


def examples(task: Task, receipt: dict, tools: list):
    """TRL conversational prompt-completion schema; one loss target per eligible call."""
    messages = [{"role": "system", "content": receipt["system"]}, {"role": "user", "content": task.question}]
    for idx, event in enumerate(receipt["events"]):
        call_id = f"call_{idx + 1}"
        function = {"name": event["name"], "arguments": event["arguments"]}
        action = {"role": "assistant", "tool_calls": [{"id": call_id, "type": "function", "function": function}]}
        if event["target"]:
            yield idx, {"prompt": messages.copy(), "completion": [action], "tools": tools}
        messages.append(action)
        if event["feedback"] is not None:
            messages.append({"role": "tool", "name": event["name"], "tool_call_id": call_id,
                             "content": canonical({"facts": event["feedback"]})})


def write_json(path, data):
    path.write_text(json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False, indent=2) + "\n",
                    encoding="utf-8", newline="\n")


def write_rows(path, rows):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        for row in rows:
            stream.write(canonical(row) + "\n")


def write_split(path, seed, pairs):
    path.mkdir()
    tasks = [item[0] for item in pairs]
    bench = DatasetManifest(
        schema_version="1.0", dataset_id="training." + path.name, dataset_version="1.0.0",
        role="development", seed_version=f"training-local-{seed}",
        description="Revealed research references, not registered Bench runner seeds or blind results.",
        cases=tuple(task.bench_case() for task in tasks),
    )
    manifest = bench.model_dump(mode="json")
    for case in manifest["cases"]:
        case["tags"].sort()
    write_json(path / "bench.json", manifest)
    write_rows(path / "linking.jsonl", ({"case_id": t.key, "fields": t.links,
                                          "queries": list(t.search)} for t in tasks))
    write_rows(path / "fixtures.jsonl", ({"case_id": t.key, "split": t.split, "fixture": asdict(t)} for t in tasks))
    write_rows(path / "receipts.jsonl", (receipt for _, (receipt, _) in pairs))
    rows, index = [], []
    action_types = Counter()
    for task, (receipt, tools) in pairs:
        if (receipt["case_id"] != task.key or receipt["execution"] != "completed" or receipt["real_model"]
                or receipt["origin"] != "synthetic_pi_scripted"
                or receipt["consent"] != "synthetic_local_research_only"):
            raise ValueError("Unexpected receipt origin or scope")
        for idx, row in examples(task, receipt, tools):
            action = receipt["events"][idx]["name"].split("__")[-1]
            action_types[action] += 1
            index.append({
                "case_id": task.key, "line": len(rows)+1, "row_sha256": digest(row), "action": action,
                "event": idx, "intent": task.intent_family, "schema": task.schema_family, "scenario": task.scenario,
                "receipt_sha256": digest(receipt), "origin": receipt["origin"], "grant": receipt["consent"],
                "after_schema_error": any(not e["target"] for e in receipt["events"][:idx]),
            })
            rows.append(row)
    if len({i["row_sha256"] for i in index}) != len(index):
        raise ValueError("Duplicate completion")
    write_rows(path / "sft.jsonl", rows)
    write_rows(path / "index.jsonl", index)
    return {
        "tasks": len(tasks), "intent_families": len({t.intent_family for t in tasks}),
        "action_targets": dict(action_types), "examples": len(rows),
        "excluded_failed_actions": sum(bool(t.invalid_sql) for t in tasks),
        "independent_total_reconciliations": sum(bool(t.check_sql) for t in tasks),
        "pi_executed_queries": sum(r["evidence_count"] for _, (r, _) in pairs),
    }


def build(out: Path, seed: int, variants: int):
    if not (0 <= seed < 2**32 and 1 <= variants <= 12):
        raise ValueError("Require uint32 seed and 1–12 month variants")
    if out.exists():
        raise FileExistsError(out)
    tasks = [t for i in range(variants) for t in collection(seed, i)]
    split_digests = ledger(tasks)
    from .capture import collect
    captures = collect(tasks)
    pairs = list(zip(tasks, captures, strict=True))
    contracts = {r["contract_sha256"] for r, _ in captures}
    if len(contracts) != 1:
        raise ValueError("Mixed contracts require a separate dataset build")
    out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out.parent) as temp:
        bundle = Path(temp) / "dataset"
        bundle.mkdir()
        write_json(bundle / "exclusion-digests.json", split_digests)
        stats = {split: write_split(bundle / split, seed, [p for p in pairs if p[0].split == split])
                 for split in split_digests}
        manifest = {
            "dataset": "dbfox.synthetic-pi-training/1", "seed": seed, "variants": variants,
            "origin": "original local synthetic; scripted reference provider + real Pi/DBFox tools",
            "license_scope": "local research only; not an external redistribution or model authorization",
            "tool_contract_sha256": contracts.pop(), "splits": stats,
            "real_model_calls": 0, "trained": False, "independent_holdout": False,
            "environment": {"python": sys.version.split()[0], "sqlite": sqlite3.sqlite_version,
                            "pi_sdk": json.loads((ROOT / "engine/pi_host/node_modules/@earendil-works/"
                                                  "pi-coding-agent/package.json").read_text())["version"]},
            "boundary_files": {name: file_hash(ROOT / name) for name in BOUNDARIES},
            "source_files": {p.name: file_hash(p) for p in Path(__file__).parent.glob("*.py")},
            "files": {p.relative_to(bundle).as_posix(): file_hash(p) for p in bundle.rglob("*") if p.is_file()},
        }
        if manifest["environment"]["pi_sdk"] != "1.10.0":
            raise ValueError("Pi version differs; requalify the training contract before exporting")
        write_json(bundle / "manifest.json", manifest)
        bundle.rename(out)
    return manifest
