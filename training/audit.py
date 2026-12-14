"""Verify a generated local bundle offline; never execute SQL/code supplied by the bundle."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from verification.bench.capabilities.dbfox_data.agent.schema import DatasetRole, load_manifest
from verification.bench.capabilities.dbfox_data.agent.scoring import ResultTable, result_sets_equivalent
from .export import examples, file_hash, ledger
from .scenarios import canonical, collection, digest


def check(test, reason):
    if not test:
        raise ValueError(reason)


def read_rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def table(rows, columns):
    return ResultTable(columns=columns, rows=tuple(tuple(row[name] for name in columns) for row in rows))


def verify_observations(task, receipt):
    case = task.bench_case()
    check(receipt["origin"] == "synthetic_pi_scripted" and receipt["real_model"] is False
          and receipt["consent"] == "synthetic_local_research_only" and receipt["execution"] == "completed"
          and receipt["authority"] == "one_disposable_readonly_sqlite", "Permission or provenance mismatch")
    ids, pending, queries = [], None, []
    blocked = []
    for event in receipt["events"]:
        name = event["name"].split("__")[-1]
        f, args = event["feedback"], event["arguments"]
        if not event["target"]:
            check(name == "sql_validate" and f["can_execute"] is False
                  and f["blocked_reasons"] == ["schema_error"], "Only schema mistakes may be context-only")
            blocked.append(args["sql"])
            continue
        if name == "sql_validate":
            check(pending is None and f["can_execute"] is True, "Missing successful validation")
            pending = f["validation_artifact_id"]
            queries.append(args["sql"])
        elif name == "sql_execute_readonly":
            check(pending and pending == args["validation_artifact_id"] == f["source_sql_artifact_id"]
                  and f["truncated"] is False, "Result not bound to last approved validation")
            pending = None
            ids.append(f["artifact_id"])
            reference = task.oracle if len(ids) == 1 else list(task.check_rows)
            labels = tuple(reference[0])
            check(result_sets_equivalent(
                table(f["rows"], labels), table(reference, labels), mode=case.result.comparison,
                ordered=True, allow_extra_columns=False, absolute_tolerance=0, relative_tolerance=0,
                exact_text_columns=labels,
            ) and f["rows"] == reference, "Receipt differs from independent Python answer")
    check(pending is None and queries == [task.sql] + ([task.check_sql] if task.check_sql else [])
          and blocked == ([task.invalid_sql] if task.invalid_sql else []), "Query or repair mismatch")
    last = receipt["events"][-1]
    check(last["name"] == "submit_answer" and len(set(ids)) == receipt["evidence_count"] == len(queries)
          and last["arguments"] == {"parts": [{"text": task.answer, "citations": ids}]},
          "Missing evidence or wrong answer")


def audit(path: Path, anchor: str):
    check(file_hash(path / "manifest.json") == anchor, "Expected manifest SHA-256 differs")
    meta = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    check(meta["real_model_calls"] == 0 and not meta["trained"] and not meta["independent_holdout"]
          and meta["dataset"] == "dbfox.synthetic-pi-training/1", "Mislabeled dataset")
    expected = {f"{split}/{f}" for split in ("train", "validation")
                for f in ("bench.json", "fixtures.jsonl", "receipts.jsonl", "index.jsonl", "linking.jsonl", "sft.jsonl")}
    for f in sorted(expected | {"exclusion-digests.json"}):
        check(file_hash(path / f) == meta["files"][f], f"Content differs: {f}")
    check(1 <= meta["variants"] <= 12 and 0 <= meta["seed"] < 2**32, "Invalid generation parameters")
    tasks = [t for i in range(meta["variants"]) for t in collection(meta["seed"], i)]
    check(ledger(tasks) == json.loads((path / "exclusion-digests.json").read_text()), "Split mismatch")
    checked = {}
    with TemporaryDirectory(prefix="dbfox-verify-") as root:
        for split in ("train", "validation"):
            base = path / split
            bench = load_manifest(base / "bench.json")
            check(bench.role == DatasetRole.DEVELOPMENT, "Cannot reuse sealed cases")
            items = [t for t in tasks if t.split == split]
            fixtures = read_rows(base / "fixtures.jsonl")
            links = read_rows(base / "linking.jsonl")
            receipts = read_rows(base / "receipts.jsonl")
            rows = read_rows(base / "sft.jsonl")
            index = read_rows(base / "index.jsonl")
            total = 0
            for t, case, fixture, label, r in zip(items, bench.cases, fixtures, links, receipts, strict=True):
                check(case == t.bench_case() and fixture["case_id"] == r["case_id"] == label["case_id"] == t.key
                      and r["contract_sha256"] == meta["tool_contract_sha256"]
                      and canonical(fixture["fixture"]) == canonical(asdict(t))
                      and label["fields"] == t.links and label["queries"] == list(t.search), "Wrong fixture")
                # Recreate using only reviewed module-level synthetic generators, never supplied SQL.
                db = Path(root) / (t.key + ".sqlite")
                t.materialize(db)
                verify_observations(t, r)
                for event, row in examples(t, r, rows[0]["tools"]):
                    item = index[total]
                    check(item["event"] == event and item["case_id"] == t.key and item["line"] == total+1
                          and item["receipt_sha256"] == digest(r) and item["row_sha256"] == digest(row)
                          and row == rows[total], "Completion mask, target or prefix mismatch")
                    total += 1
            check(total == len(index) == len(rows) == meta["splits"][split]["examples"], "Wrong number of rows")
            checked[split] = {"tasks": len(items), "verified_completion_targets": total}
    return checked


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--manifest-sha256", required=True)
    options = parser.parse_args()
    print(canonical(audit(options.bundle, options.manifest_sha256)))
