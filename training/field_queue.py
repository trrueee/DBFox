"""Serial operator-supervised batch. Resume by skipping every started run."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

from training.field_cases import CASES, PREVIOUS


def plan(tasks):
    for label in dict.fromkeys(tasks):
        case = label.removesuffix("+history")
        history = case != label
        if case not in CASES or case == "office" or (history and case not in PREVIOUS):
            raise ValueError(label)
        if case == "revise" and not history:
            raise ValueError("revise requires history")
        yield label, case, history


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("tasks", nargs="+")
    parser.add_argument("--card-ref", required=True)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--allow-transfer", action="store_true")
    args = parser.parse_args()
    if args.live != args.allow_transfer:
        parser.error("Specify both live and transfer consent")
    for label, case, history in list(plan(args.tasks)):
        folder = args.root / label
        if folder.exists():
            print("Skipping existing attempt", label, flush=True)
            continue
        command = [
            sys.executable,
            "-m",
            "training.field_run",
            case,
            str(folder),
            "--card-ref",
            args.card_ref,
        ]
        if history:
            command.append("--history")
        if args.live:
            command.extend(["--live", "--allow-transfer"])
        print("Starting", label, flush=True)
        subprocess.run(command, check=True)
        if args.live and not (folder / "raw/outcome.json").exists():
            sys.exit("Prior session incomplete")
        if args.live:
            result = json.loads((folder / "raw/outcome.json").read_text(encoding="utf8"))
            if result["status"] != "completed":
                sys.exit(
                    "Batch paused after incomplete run. Check gateway and balance before resuming."
                )
