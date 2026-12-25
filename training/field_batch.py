"""Summarize gateway observations without publishing model or project content."""

import argparse
from collections import Counter
import json
from pathlib import Path

from training.field_cases import CASES, VERSION
from training.field_check import artifact_check, fingerprint, require
from training.field_review import inspect_events, load


def observations(root):
    setup = load(root / "setup.json")
    manifest = load(Path(__file__).with_name("field-manifest.json"))
    task = CASES[setup["case"]]
    baseline = manifest["environments"][task.environment]
    require(
        setup["live"]
        and setup["version"] == VERSION
        and setup["profile"].get("route") == "card"
        and setup["profile"]["id"] == "deepseek-v4-pro",
        "Expected gateway run",
    )
    require(
        setup["inputs"] == baseline["files"] and setup["reference"] == baseline["oracle_sha256"],
        "Unrecognized data",
    )
    require(
        all(fingerprint(root / "project" / name) == digest for name, digest in setup["inputs"].items()),
        "Changed input",
    )
    for phase in ["history", "raw"] if setup["history"] else ["raw"]:
        path = root / phase / "events.jsonl"
        if phase == "raw" and not path.exists():
            # An interrupted process can leave only the observer's original log.
            (path,) = root.glob("tmp*/pi/events.jsonl")
        events = [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]
        result = root / phase / "outcome.json"
        outcome = load(result) if result.exists() else None
        case = "remember" if phase == "history" else setup["case"]
        if outcome:
            require(outcome["case"] == case, "Wrong task")
            require(fingerprint(root / "reference.json") == setup["reference"], "Reference changed")
        stats, _, _ = inspect_events(events, "dbfox", "deepseek-v4-pro", outcome)
        require(
            not {"unexpected_model", "unexpected_request_model"}.intersection(stats["problems"]),
            "Mixed models",
        )
        stats.pop("pi_estimate_usd")
        row = dict(
            case=case,
            split=CASES[case].split,
            events_sha256=fingerprint(path),
            status=outcome["status"] if outcome else "interrupted",
            seconds=outcome["seconds"] if outcome else None,
            **stats
        )
        if outcome and case in {"mart", "supply"} and load(root / "checks.json").get("artifact"):
            row["csv_sha256"] = artifact_check(case, root / "project", load(root / "reference.json"))
        yield row


def summarize(roots):
    rows = [row for root in roots for row in observations(root)]
    require(len({r["events_sha256"] for r in rows}) == len(rows), "Duplicate trajectory")
    tokens = Counter()
    for row in rows:
        tokens.update(row["tokens"])
    return dict(
        model="deepseek-v4-pro",
        requests=sum(r["requests"] for r in rows),
        http_responses=sum(r["http_responses"] for r in rows),
        reported_tokens=dict(tokens),
        billed_usd=None,
        sessions=rows,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roots", type=Path, nargs="+")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    report = summarize(args.roots)
    with args.out.open("x", encoding="utf8") as f:
        json.dump(report, f, indent=2)
        f.write("\n")
