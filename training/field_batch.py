"""Summarize gateway observations without publishing model or project content."""

import argparse
from collections import Counter
from dataclasses import asdict
import json
from pathlib import Path

from training.field_cases import CASES, VERSION, PREVIOUS, SERIES
from training.field_check import artifact_check, fingerprint, require
from training.field_review import inspect_events, load, review, provider_route, requested_task


def background(root):
    folder = root / "trigger"
    states = load(folder / "states.json")
    outcome = load(folder / "outcome.json")
    usage = load(folder / "usage.json")
    require(
        states[-1]["status"] == outcome["status"]
        and outcome["run"] in (states[-1]["last"], states[-1]["run"]),
        "Mismatched trigger",
    )
    return dict(
        states=[s["status"] for s in states],
        seconds=outcome["seconds"],
        product_turns=len(usage),
        requests=None,
        http_responses=None,
        total_tokens=sum(r["usage"]["total_tokens"] for r in usage),
        calls=sum(len(r["tools"]) for r in usage),
        usage_sha256=fingerprint(folder / "usage.json"),
        outcome_sha256=fingerprint(folder / "outcome.json"),
    )


def observations(root):
    setup = load(root / "setup.json")
    manifest = load(Path(__file__).with_name("field-manifest.json"))
    task = CASES[setup["case"]]
    baseline = manifest["environments"][task.environment]
    require(setup["live"] and setup["version"] == VERSION, "Expected live run")
    require(setup["task"] == json.loads(json.dumps(asdict(task))), "Task changed")
    series = setup.get("series")
    base = root.parent if series else root
    project = root if series == "none" and setup["case"] not in SERIES else base
    require(
        setup["inputs"] == baseline["files"] and setup["reference"] == baseline["oracle_sha256"],
        "Unrecognized data",
    )
    require(
        all(
            fingerprint(project / "project" / name) == digest
            for name, digest in setup["inputs"].items()
        ),
        "Changed input",
    )
    phases = ["history", "raw"] if setup["history"] else ["raw"]
    for phase in phases:
        path = root / phase / "events.jsonl"
        if phase == "raw" and not path.exists():
            # An interrupted process can leave only the observer's original log.
            logs = list(root.glob("tmp*/pi/events.jsonl"))
            if (
                not logs
                and setup["history"]
                and load(root / "history/outcome.json")["status"] != "completed"
            ):
                break
            (path,) = logs
        events = [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]
        result = root / phase / "outcome.json"
        outcome = load(result) if result.exists() else None
        case = PREVIOUS[setup["case"]] if phase == "history" else setup["case"]
        if outcome:
            require(outcome["case"] == case, "Wrong task")
            require(fingerprint(base / "reference.json") == setup["reference"], "Reference changed")
        stats, requests, _ = inspect_events(events, *provider_route(setup), outcome)
        if requests and case != "edit":
            require(requested_task(requests[0]["messages"], CASES[case].question), "Wrong prompt")
        require(
            not {"unexpected_model", "unexpected_request_model"}.intersection(stats["problems"]),
            "Mixed models",
        )
        stats.pop("pi_estimate_usd")
        row = dict(
            case=case,
            model=provider_route(setup)[1],
            environment=setup["environment"],
            series=series,
            phase=phase,
            history=setup["history"],
            split=CASES[case].split,
            events_sha256=fingerprint(path),
            status=outcome["status"] if outcome else "interrupted",
            seconds=outcome["seconds"] if outcome else None,
            **stats
        )
        if outcome:
            row["outcome_sha256"] = fingerprint(result)
            approvals = outcome["approvals"]
            row["approvals"] = len(approvals)
            if all("seconds" in a for a in approvals):
                row["approval_seconds"] = round(sum(a["seconds"] for a in approvals), 3)
        if phase == phases[0] and "registration_seconds" in setup:
            row["registration_seconds"] = setup["registration_seconds"]
        if series:
            from training.field_run import KNOWLEDGE

            seed = setup["knowledge"]
            require(seed == KNOWLEDGE.get(series), "Mismatched project guidance")
            row["seed_in_first_request"] = (
                seed in json.dumps(requests[0]["messages"], ensure_ascii=False)
                if seed and requests
                else None
            )
            row["executions"] = dict(
                Counter(
                    event["toolName"] for event in events if event["event"] == "execution_start"
                )
            )
            if outcome:
                before = setup["before"]
                after = load(root / "checks.json")["after"]
                row["changed_files"] = sum(
                    before.get(k) != after.get(k) for k in before.keys() | after.keys()
                )
        if (
            outcome
            and case in {"mart", "supply", "claims"}
            and load(root / "checks.json").get("artifact")
        ):
            row["csv_sha256"] = artifact_check(
                case, root / "project", load(root / "reference.json")
            )
        if outcome and case == "propensity" and load(root / "checks.json").get("artifact"):
            row["holdout"] = artifact_check(case, root / "project", load(root / "reference.json"))
            require(row["holdout"] == load(root / "checks.json")["artifact"], "Scores changed")
        if phase == "raw" and (root / "trigger/usage.json").exists():
            row["background"] = background(root)
        if phase == "raw" and (root / "review.json").exists():
            decision = load(root / "review.json")
            require(
                decision["hashes"]["raw/events.jsonl"] == row["events_sha256"]
                and decision["hashes"]["raw/outcome.json"] == fingerprint(result),
                "Stale review",
            )
            row["preliminary"] = decision["verdict"]
            if task.split == "train" and (
                decision["verdict"] == "pass" or decision.get("fragments")
            ):
                row["candidate"] = review(root, index_only=True)
        yield row


def summarize(roots):
    rows = [row for root in roots for row in observations(root)]
    require(len({r["events_sha256"] for r in rows}) == len(rows), "Duplicate trajectory")
    require(len({row["model"] for row in rows}) == 1, "Mixed routes")
    tokens = Counter()
    for row in rows:
        tokens.update(row["tokens"])
    return dict(
        model=rows[0]["model"],
        requests=sum(r["requests"] for r in rows),
        http_responses=sum(r["http_responses"] for r in rows),
        reported_tokens=dict(tokens),
        background_tokens=sum(r.get("background", {}).get("total_tokens", 0) for r in rows),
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
