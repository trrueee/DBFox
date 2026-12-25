"""Paired descriptive results. A numeric hit is only a candidate for human review."""

from collections import Counter
import csv
from hashlib import sha256
import json
from pathlib import Path
import re
import sys


def observed(trace, expected, note):
    # Only count replies actually present in a subsequent model request.
    names = {}
    seen = set()
    useful = empty = sql = match = 0
    retrieved = False
    for step in trace:
        for msg in step.get("messages", []):
            if msg["role"] == "assistant":
                for call in msg.get("tool_calls", []):
                    names[call["id"]] = call["function"]["name"].split("__")[-1]
            if msg["role"] != "tool" or msg["tool_call_id"] in seen:
                continue
            ident = msg["tool_call_id"]
            seen.add(ident)
            try:
                reply = json.loads(msg["content"])
            except (ValueError, TypeError):
                continue
            if not isinstance(reply, dict) or reply.get("status") != "succeeded":
                continue
            facts = reply.get("facts") or {}
            name = names.get(ident, "")
            if name in {"schema_search", "schema_list", "schema_inspect"}:
                count = facts.get("returned_count", facts.get("inspection_count"))
                if count is not None:
                    useful += int(count > 0)
                    empty += int(count == 0)
            if note and note in json.dumps(facts, ensure_ascii=False):
                retrieved = True
            if name in {"query_data", "sql_execute_readonly"} and "rows" in facts:
                sql += 1
                values = row_values(facts["rows"])
                match += int(not facts.get("truncated") and expected == values)
    return dict(
        nonempty=useful, empty=empty, sql_seen=sql, sql_value_match=match, note_seen=int(retrieved)
    )


def row_values(rows):
    return Counter(tuple(sorted(str(v) for v in record.values())) for record in rows)


def score(row, note=None):
    expected = Counter(v for record in row["expected"] for v in record.values())
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", row["answer"] or "")
    numbers = Counter(re.findall(r"(?<![\d.])-?\d+(?!\d|\.\d)", text))
    hit = row["status"] == "completed" and expected <= numbers and not row["cut"]
    invocation_text = "<tool_call>" in text or ('"arguments"' in text and '"name"' in text)
    calls = row["calls"]
    ok = [name.split("__")[-1] for name, s in calls if s == "succeeded"]
    errors = [j for j, (_, s) in enumerate(calls) if s in ("failed", "rejected")]
    trace = row["trace"]
    recovered = any(
        name.endswith(("query_data", "sql_execute_readonly")) and state == "succeeded"
        for name, state in (calls[errors[0] + 1 :] if errors else [])
    )
    return dict(
        status=row["status"],
        **observed(trace, row_values(row["expected"]), note),
        cut=int(row["cut"]),
        turns=len(trace),
        calls=len(calls),
        parsed=sum(len(i.get("target", {}).get("tool_calls", [])) for i in trace),
        at_token_limit=sum(i.get("generated_tokens") == 192 for i in trace),
        discovery=sum(n.startswith("schema_") for n in ok),
        executed=sum(n in {"query_data", "sql_execute_readonly"} for n in ok),
        errors=len(errors),
        after_error=int(recovered),
        numeric_hit=int(hit),
        answer_candidate=int(hit and not invocation_text),
        tokens_in=sum(i["input_tokens"] for i in trace),
        tokens_out=sum(i["generated_tokens"] for i in trace),
        generate_s=round(sum(i["seconds"] for i in trace), 2),
        wall_s=row["seconds"],
        peak_mib=round(max(i["peak_bytes"] for i in trace) / 2**20),
    )


def check_transfer(row, task, enabled, statement):
    controls = row["controls"]
    if len(controls) != 1 + int(enabled == 1):
        raise ValueError("Missing control session")
    readback = json.loads(controls[-1][-1]["messages"][-1]["content"])
    notes = readback["facts"].get("agent_notes") or {}
    statements = [i["finding"]["statement"] for i in notes.get("items", [])]
    messages = row["trace"][0]["messages"]
    if (
        readback["status"] != "succeeded"
        or (enabled != 2 and statements != ([statement] if enabled else []))
        or messages[-1]["role"] != "user"
        or messages[-1]["content"] != [{"type": "text", "text": task.question}]
        or statement in json.dumps(messages, ensure_ascii=False)
        or any(m["role"] in ("tool", "assistant") for m in messages)
    ):
        raise ValueError("Invalid cross-session control")
    if enabled == 2:
        prior = row["retention"]
        if statement not in json.dumps(prior["trace"][0]["messages"][-1], ensure_ascii=False):
            raise ValueError("Missing retention request")
    return len(statements)


def updates(root):
    result = {}
    for name, parent in [
        ("lora1", None),
        ("lora2", None),
        ("lora3", "lora2"),
        ("answer1", "lora3"),
        ("answer8", "lora3"),
    ]:
        path = root / name
        record = json.loads((path / "study.json").read_text(encoding="utf8"))
        data = root / ("extended.jsonl" if parent else "train.jsonl")
        if (
            sha256((path / "adapter_model.safetensors").read_bytes()).hexdigest()
            != record["adapter_sha256"]
            or sha256(data.read_bytes()).hexdigest() != record["data_sha256"]
            or record.get("parent") != (result[parent]["adapter_sha256"] if parent else None)
            or len(record["losses"]) != record["epochs"] * record["cases"]
            or record["initial"] == record["final"]
        ):
            raise ValueError(name)
        result[name] = record
    return result


def report(root, out, records=None):
    from training.pi_study import NOTES, tasks
    from training.scenarios import digest
    from dataclasses import asdict

    data = []
    for phase in ("dev", "test", "transfer"):
        for task in tasks(phase):
            source = None
            for e in [1, 0] if task.scenario in {"refund", "repricing"} else [1]:
                for k in {"dev": [0], "test": [0, 1], "transfer": [0, 1, 2]}[phase]:
                    key = f"{task.scenario}-{task.key[-6:]}-E{e}K{k}"
                    models = ["base", "fit3"] if phase == "transfer" else ["base", "fit", "fit2", "fit3"]
                    if phase == "dev":
                        models.extend(["answer1", "answer8"])
                    for name in models:
                        prefix = "retain" if k == 2 else ("" if phase == "test" else phase)
                        folder = root / (prefix + name)
                        row = json.loads((folder / (key + ".json")).read_text(encoding="utf8"))
                        if (
                            row["key"] != key
                            or row["split"] != task.split
                            or row["task_digest"] != digest(asdict(task))
                            or row["expected"] != task.oracle
                            or (source and source != row["dataset"])
                        ):
                            raise ValueError(key)
                        source = row["dataset"]
                        available = None
                        if phase == "transfer":
                            available = check_transfer(row, task, k, NOTES[task.scenario])
                        prior = row.get("retention") or {}
                        data.append(
                            dict(
                                split=phase,
                                case=task.scenario,
                                E=e,
                                K=k,
                                model=name,
                                notes_available=available,
                                prior_status=prior.get("status"),
                                prior_turns=len(prior.get("trace", [])),
                                prior_tokens=sum(i["generated_tokens"] for i in prior.get("trace", [])),
                                prior_note_calls=sum(
                                    n.endswith("__catalog_note") for n, _ in prior.get("calls", [])
                                ),
                                **score(row, NOTES[task.scenario] if phase == "transfer" else None),
                                dataset=source,
                                task_digest=row["task_digest"],
                            )
                        )
    if records:
        records.write_text(json.dumps(updates(root), indent=2) + "\n", encoding="utf8")
    with out.open("w", encoding="utf8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(data[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(data)


if __name__ == "__main__":
    report(*map(Path, sys.argv[1:]))
