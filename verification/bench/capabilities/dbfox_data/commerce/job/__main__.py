"""Run the local rehearsal against synthetic sources only. No model or HTTP server."""
from __future__ import annotations

import argparse
from pathlib import Path
import sqlite3
import sys

from engineering.local_job import Rejected, canonical, digest
from .fixture import VARIANTS, create, jobs, resolve


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for name in ("init", "plan", "run", "status", "readback"):
        cmd = sub.add_parser(name)
        cmd.add_argument("root", type=Path, help="new/private local fixture directory, not DBFox runtime")
        if name in ("plan", "run"):
            cmd.add_argument("--variant", choices=VARIANTS, default="base")
        if name == "run":
            cmd.add_argument("--approve", required=True, help="exact plan_sha256 printed by plan")
            cmd.add_argument("--retry-failed", action="store_true")
        if name in ("status", "readback"):
            cmd.add_argument("--job-id", help="defaults to the last successful publication")
    args = parser.parse_args()
    root = args.root.absolute()
    try:
        if args.action == "init":
            payload = create(root)
        elif args.action == "plan":
            job = jobs(root, args.variant)
            payload = {"job_id": job.job_id, "plan_sha256": digest(job.plan), "plan": job.plan}
        elif args.action == "run":
            job = jobs(root, args.variant, publish=True)
            payload = job.run(args.approve, retry_failed=args.retry_failed)
        else:
            job, payload = resolve(root, args.job_id)
            if args.action == "readback":
                from .readback import readback
                payload = readback(job, payload)
        print(canonical(payload))
        return 3 if args.action == "run" and payload["state"] != "succeeded" else 0
    except (OSError, LookupError, Rejected, sqlite3.Error, ValueError) as exc:
        reason = exc.rule if isinstance(exc, Rejected) else type(exc).__name__
        print(canonical({"state": "rejected", "reason": reason}))
        return 2
    except Exception as exc:
        # Do not expose SQL, local paths, request headers or response bodies.
        print(canonical({"state": "error", "reason": type(exc).__name__}))
        return 4


if __name__ == "__main__":
    sys.exit(main())
