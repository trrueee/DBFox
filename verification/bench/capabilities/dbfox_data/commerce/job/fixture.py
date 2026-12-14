"""Private rehearsal workspace with three owner-approved *synthetic* input pairs."""
from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from engineering.local_job import Grant, Json, LocalJobs, MAX_INPUT, canonical, digest, file_hash
from ...agent.runtime import dataset_seed_path, seed_sqlite_database
from .model import bundle


VARIANTS = ("base", "corrected", "malformed")
AUTHORITY = "fixture.json"


def _files(variant: str) -> dict[str, str]:
    if variant not in VARIANTS:
        raise PermissionError("unknown_variant")
    return {"orders": variant + "-orders.sqlite",
            "stock": "corrected-stock.sqlite" if variant == "corrected" else "base-stock.sqlite"}


def create(root: Path) -> Json:
    root.mkdir(mode=0o700, parents=False, exist_ok=False)
    model, _ = bundle()
    versions = {}
    seeds = {"orders": dataset_seed_path("commerce-v1"), "stock": Path(__file__).resolve().parents[1] / "warehouse.sql"}
    for variant in VARIANTS:
        for resource, name in _files(variant).items():
            if name in versions:
                continue
            path = root / name
            seed_sqlite_database(path, seeds[resource])
            # Variation is generated *before* sealing; the runner never updates sources.
            if variant != "base":
                with closing(sqlite3.connect(path)) as db, db:
                    if variant == "malformed":
                        db.execute("UPDATE t_basket_12 SET subtotal_cent=subtotal_cent+77 WHERE detail_no=6")
                    elif resource == "orders":
                        db.execute("UPDATE t_trade_01 SET settled_cent=settled_cent+100 WHERE trade_no='A04'")
                        db.execute("UPDATE t_basket_12 SET subtotal_cent=subtotal_cent+100 WHERE detail_no=6")
                        db.execute("INSERT INTO t_reverse_03 VALUES ('R10','A03','success','2026-10-05T00:00:00Z',10)")
                    else:
                        db.execute("UPDATE inv_07 SET available_units=8 WHERE item_code='0007' AND site='east'")
            versions[name] = file_hash(path, MAX_INPUT)
    manifest = {"format": "dbfox_synthetic_job_1", "project": "demo_" + uuid4().hex,
                "inputs": versions, "model_sha256": digest(model),
                "seeds": {key: file_hash(file, MAX_INPUT) for key, file in seeds.items()}}
    (root / AUTHORITY).write_text(canonical(manifest), encoding="utf-8")
    return manifest


def jobs(root: Path, variant: str, *, publish: bool = False) -> LocalJobs:
    path = root / AUTHORITY
    if root.is_symlink() or path.is_symlink() or not path.is_file() or path.stat().st_size > 4096:
        raise PermissionError("not_a_fixture")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest["format"] != "dbfox_synthetic_job_1":
        raise PermissionError("not_a_fixture")
    model, build = bundle()
    grant = Grant(
        project=manifest["project"], root=root, can_publish=publish,
        sources=tuple((key, name, manifest["inputs"][name]) for key, name in _files(variant).items()),
        model_sha256=manifest["model_sha256"],
    )
    return LocalJobs(grant, manifest["project"], model, build)


def resolve(root: Path, job_id: str | None) -> tuple[LocalJobs, Json]:
    # Only the fixture host holds all three grants. LocalJobs.status() itself
    # cannot disclose another project's or another input version's job.
    for variant in VARIANTS:
        job = jobs(root, variant)
        if job_id is not None and job.job_id != job_id:
            continue
        try:
            return job, job.status(job_id)
        except LookupError:
            continue
    raise LookupError("no_such_job")
