"""Single CLI for Core, Capability and Composition benchmark suites."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
from importlib.metadata import EntryPoint
import json
from pathlib import Path
import sys

from verification.bench.capabilities.dbfox_data.agent import cli as data_agent_cli
from verification.bench.capabilities.dbfox_data.agent.comparison import (
    compare_summaries as compare_data_summaries,
)
from verification.bench.catalog import SUITES
from verification.bench.framework.comparison import compare_summaries, load_summary
from verification.bench.framework.reporting import all_trials_passed
from verification.bench.framework.schema import load_suite_manifest


ROOT = Path(__file__).resolve().parents[2]
def _stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def _parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m verification.bench")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="list versioned benchmark suites")

    validate = commands.add_parser("validate", help="validate suite and dataset contracts")
    validate.add_argument("suite", nargs="?", choices=sorted(SUITES))

    run = commands.add_parser("run", help="execute a suite through production boundaries")
    run.add_argument("suite", choices=sorted(SUITES))
    run.add_argument("--case", action="append", default=[])
    run.add_argument("--tag", action="append", default=[])
    run.add_argument("--repetitions", type=int, default=1)
    run.add_argument("--dataset", type=Path)
    run.add_argument("--output", type=Path)
    run.add_argument("--local-model-profile", type=Path, help="Existing managed local profile for the Data Agent suite")
    run.add_argument("--pi-sdk-root", type=Path, help="Opt into the isolated Pi SDK comparison with the local model")
    run.add_argument("--keep-runtime", action="store_true", help="Keep the Data Agent suite's isolated synthetic runtime and evidence")

    calibrate = commands.add_parser("calibrate", help="calibrate a suite-owned scorer")
    calibrate.add_argument("suite", choices=["capability.dbfox_data.agent"])
    calibrate.add_argument("--fixtures", type=Path)
    calibrate.add_argument("--output", type=Path)

    replay = commands.add_parser("replay", help="re-score a stored suite trace")
    replay.add_argument("suite", choices=["capability.dbfox_data.agent"])
    replay.add_argument("--dataset", type=Path)
    replay.add_argument("--trials", type=Path, required=True)
    replay.add_argument("--output", type=Path, required=True)

    compare = commands.add_parser("compare", help="apply generic paired regression gates")
    compare.add_argument("--baseline", type=Path, required=True)
    compare.add_argument("--candidate", type=Path, required=True)
    compare.add_argument("--output", type=Path, required=True)
    return parser.parse_args(argv)


def _validate_suite(suite_id: str) -> dict[str, object]:
    registration = SUITES[suite_id]
    path = registration.manifest_path
    manifest = load_suite_manifest(path)
    dataset_path = path.parent / manifest.dataset
    case_count = registration.case_count(dataset_path)
    return {**manifest.public_summary(), "case_count": case_count}


def _run_data_cli(command: str, args: argparse.Namespace) -> int:
    forwarded = [command]
    if command == "real":
        if args.dataset:
            forwarded.extend(["--dataset", str(args.dataset)])
        for tag in args.tag:
            forwarded.extend(["--tag", tag])
        for case_id in args.case:
            forwarded.extend(["--case", case_id])
        forwarded.extend(["--repetitions", str(args.repetitions)])
        if args.local_model_profile is not None:
            forwarded.extend(["--local-model-profile", str(args.local_model_profile)])
        if args.pi_sdk_root is not None:
            forwarded.extend(["--pi-sdk-root", str(args.pi_sdk_root)])
        if args.keep_runtime:
            forwarded.append("--keep-runtime")
    elif command == "calibrate" and args.fixtures:
        forwarded.extend(["--suite", str(args.fixtures)])
    elif command == "replay":
        if args.dataset:
            forwarded.extend(["--dataset", str(args.dataset)])
        forwarded.extend(["--trials", str(args.trials)])
    if args.output:
        forwarded.extend(["--output", str(args.output)])
    return data_agent_cli.main(forwarded)


def main(argv: list[str] | None = None) -> int:
    args = _parse(argv)
    if args.command == "list":
        print(json.dumps([_validate_suite(item) for item in sorted(SUITES)], indent=2))
        return 0
    if args.command == "validate":
        selected = [args.suite] if args.suite else sorted(SUITES)
        print(json.dumps([_validate_suite(item) for item in selected], indent=2))
        return 0
    if args.command == "compare":
        baseline = load_summary(args.baseline)
        candidate = load_summary(args.candidate)
        suite_id = str((candidate.get("suite") or {}).get("suite_id") or "")
        if suite_id == "capability.dbfox_data.agent":
            result = compare_data_summaries(baseline, candidate)
        else:
            result = compare_summaries(baseline, candidate)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(result.model_dump(mode="json"), indent=2),
            encoding="utf-8",
        )
        return 0 if result.passed else 1
    if args.command == "calibrate":
        return _run_data_cli("calibrate", args)
    if args.command == "replay":
        return _run_data_cli("replay", args)
    registration = SUITES[args.suite]
    if args.pi_sdk_root and (not args.local_model_profile or registration.delegated_cli != "data-agent"):
        raise SystemExit("Pi comparison requires capability.dbfox_data.agent and --local-model-profile.")
    if registration.delegated_cli != "data-agent" and (args.local_model_profile is not None or args.keep_runtime):
        raise SystemExit("Local profile and retained runtime options currently apply to capability.dbfox_data.agent.")
    if registration.delegated_cli == "data-agent":
        if args.output is None:
            args.output = ROOT / "output" / "agent-evaluation" / f"data-agent-{_stamp()}"
        return _run_data_cli("real", args)
    if registration.runner_entry_point is None:
        raise RuntimeError(f"Suite {args.suite} has no executable runner")
    if args.dataset is not None or args.tag:
        raise ValueError("--dataset and --tag are only supported by the Data Agent suite")
    slug = args.suite.replace(".", "-")
    output = args.output or ROOT / "output" / "agent-evaluation" / f"{slug}-{_stamp()}"
    # Loading a selected execution owner is the boundary at which product
    # modules may be imported. Catalog discovery must not bind engine.db.
    runner = EntryPoint(name=args.suite, value=registration.runner_entry_point, group="dbfox.bench").load()
    summary = runner(
        output_dir=output,
        repetitions=args.repetitions,
        case_ids=frozenset(args.case),
    )
    print(f"REPORT={output / 'report.md'}")
    return 0 if all_trials_passed(summary) else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
