"""Persist a successful analysis as a reusable plan in its owning workspace."""
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Literal
from uuid import uuid4

from dbfox_dlc_api import Field, json_dumps

from .contracts import ComputeInputBinding, ComputeResultSource
from .dataset_compute import ComputeReceipt, ComputeRequest, DatasetRef, NamedInput, _Request, _authorized, _deny
from .python_exchange_wire import encode
from .workbook_query import open_workbook_query


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS analysis_plans (
        plan_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, session_id TEXT NOT NULL,
        title TEXT NOT NULL, created_at TEXT NOT NULL, plan TEXT NOT NULL
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS ix_analysis_plans_owner "
               "ON analysis_plans (project_id, session_id, created_at DESC, plan_id DESC)")
    db.execute("""CREATE TABLE IF NOT EXISTS analysis_plan_runs (
        plan_id TEXT NOT NULL REFERENCES analysis_plans(plan_id) ON DELETE CASCADE,
        dataset_id TEXT PRIMARY KEY, recorded_at TEXT NOT NULL, outcome TEXT NOT NULL
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS ix_analysis_plan_runs_lineage "
               "ON analysis_plan_runs (plan_id, recorded_at DESC, dataset_id DESC)")


class PlanKey(_Request):
    plan_id: str = Field(pattern=r"^plan_[a-f0-9]{32}$")


class PlanListRequest(_Request):
    offset: int = Field(default=0, ge=0, le=10_000)


class PlanCreate(DatasetRef):
    title: str = Field(min_length=1, max_length=100)


class PlanRun(PlanKey):
    confirm_exact_versions: Literal[True]


class OriginalResult(DatasetRef):
    row_count: int
    sha256: str
    result_artifact_id: str


class FrozenPlan(PlanKey):
    title: str
    created_at: str
    program: str = Field(min_length=1, max_length=8192)
    program_sha256: str
    inputs: tuple[ComputeInputBinding, ...] = Field(min_length=2, max_length=4)
    original: OriginalResult


class PlanSummary(PlanKey):
    title: str
    created_at: str


class PlanList(_Request):
    plans: tuple[PlanSummary, ...]
    next_offset: int | None


class RecordedOutcome(DatasetRef):
    recorded_at: str
    row_count: int
    run_id: str
    snapshot_artifact_id: str
    sha256: str
    schema_matches: bool
    captured_values_match: bool | None


class PlanDetail(_Request):
    plan: FrozenPlan
    recent_runs: tuple[RecordedOutcome, ...]


class PlanResult(_Request):
    receipt: ComputeReceipt
    outcome: RecordedOutcome


def _versioned_program(store, context, ref):
    handle = _authorized(store, context, ref)
    if not isinstance(handle.source, ComputeResultSource):
        _deny("PLAN_REQUIRES_COMPUTED_RESULT")
    bundle = store.resolve(handle.source.resource)
    if (not bundle.compute_program
            or sha256(bundle.compute_program.encode()).hexdigest() != handle.source.computation.program_sha256):
        _deny("PLAN_CHANGED")
    return handle, bundle.compute_program


def _fingerprint(result):
    # Compare typed row multisets in the two retained windows, not file
    # bytes or ordering. Unsupported representation is "not compared."
    if result.row_count > 1000 or len(result.columns) * result.row_count > 128_000:
        return None
    row_hashes = []
    size = 0
    try:
        with open_workbook_query(result) as db:
            cur = db.execute("SELECT * FROM main.data")
            shape = [(col.name, col.type) for col in result.columns]
            if [(str(col[0]), str(col[1])) for col in cur.description] != shape:
                return None
            while batch := cur.fetchmany(16):
                for source in batch:
                    data = []
                    for value, (_, dtype) in zip(source, shape, strict=True):
                        if isinstance(value, timedelta):
                            data.append([value.days, value.seconds, value.microseconds])
                        else:
                            data.append(encode(value, dtype))
                    encoded = json_dumps(data, canonical=True).encode()
                    size += len(encoded)
                    if size > 8 * 1024 * 1024 or len(row_hashes) >= result.row_count:
                        return None
                    row_hashes.append(sha256(encoded).hexdigest())
        if len(row_hashes) != result.row_count:
            return None
    except (ValueError, TypeError, OSError, OverflowError):
        return None
    return sha256(json_dumps([shape, sorted(row_hashes)], canonical=True).encode()).hexdigest()


def plan_operations(store, compute, operation):
    def load(key, context):
        with store._connect() as db:
            row = db.execute("SELECT plan FROM analysis_plans WHERE plan_id = ? AND project_id = ? AND session_id = ?",
                             (key.plan_id, context.project_id, context.session_id)).fetchone()
        if row is None:
            _deny("PLAN_UNAVAILABLE")
        plan = FrozenPlan.model_validate_json(row["plan"])
        original, program = _versioned_program(store, context, plan.original)
        if (original.file_sha256 != plan.original.sha256 or original.row_count != plan.original.row_count
                or original.source.result_artifact_id != plan.original.result_artifact_id
                or original.source.computation.inputs != plan.inputs or program != plan.program
                or original.source.computation.program_sha256 != plan.program_sha256):
            _deny("PLAN_CHANGED")
        return plan, original

    def save(data, context):
        title = data.title.strip()
        if not title:
            _deny("PLAN_TITLE_REQUIRED")
        original, program = _versioned_program(store, context, data)
        plan = FrozenPlan(
            plan_id="plan_" + uuid4().hex, title=title, created_at=datetime.now(UTC).isoformat(),
            inputs=original.source.computation.inputs, program=program,
            program_sha256=original.source.computation.program_sha256,
            original=OriginalResult(database_id=original.id, resource_version=original.scope_version,
                row_count=original.row_count, sha256=original.file_sha256,
                result_artifact_id=original.source.result_artifact_id),
        )
        with store._connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM retired_dataset_sessions WHERE id = ?", (context.session_id,)).fetchone():
                _deny("PLAN_UNAVAILABLE")
            if db.execute("SELECT COUNT(*) FROM analysis_plans WHERE project_id = ? AND session_id = ?",
                          (context.project_id, context.session_id)).fetchone()[0] >= 100:
                _deny("PLAN_LIMIT")
            # The same Data authority is checked again under the write fence.
            saved, source = _versioned_program(store, context, data)
            if saved != original or source != plan.program:
                _deny("PLAN_CHANGED")
            db.execute("INSERT INTO analysis_plans VALUES (?,?,?,?,?,?)", (plan.plan_id, context.project_id,
                context.session_id, plan.title, plan.created_at, plan.model_dump_json()))
        return plan

    def listing(data, context):
        with store._connect() as db:
            rows = db.execute("SELECT plan_id, title, created_at FROM analysis_plans WHERE project_id = ? "
                              "AND session_id = ? ORDER BY created_at DESC, plan_id DESC LIMIT 21 OFFSET ?",
                              (context.project_id, context.session_id, data.offset)).fetchall()
        return PlanList(plans=tuple(PlanSummary.model_validate(dict(row)) for row in rows[:20]),
                        next_offset=data.offset + 20 if len(rows) > 20 else None)

    def detail(key, context):
        plan, _ = load(key, context)
        with store._connect() as db:
            rows = db.execute("SELECT outcome FROM analysis_plan_runs WHERE plan_id = ? "
                              "ORDER BY recorded_at DESC, dataset_id DESC LIMIT 20", (plan.plan_id,)).fetchall()
        return PlanDetail(plan=plan, recent_runs=tuple(RecordedOutcome.model_validate_json(row["outcome"])
                                                       for row in rows))

    def rerun(key, context):
        plan, original = load(key, context)
        exact = tuple(NamedInput(alias=item.alias, database_id=item.resource.id,
                                 resource_version=item.resource.version) for item in plan.inputs)
        # This is the normal Workbench SQL pipeline and retains its
        # own validate, admission, immutable Artifact and snapshot.
        receipt = compute(ComputeRequest(inputs=exact, language="sql", program=plan.program), context)
        if receipt.database_id == original.id or receipt.source.computation.inputs != plan.inputs:
            _deny("PLAN_RESULT_CHANGED")
        result = _authorized(store, context, receipt)
        same_schema = [(c.name, c.type) for c in original.columns] == [(c.name, c.type) for c in result.columns]
        same = False
        if same_schema and original.row_count == receipt.row_count:
            before, after = _fingerprint(original), _fingerprint(result)
            same = before == after if before is not None and after is not None else None
        outcome = RecordedOutcome(
            database_id=receipt.database_id, resource_version=receipt.resource_version,
            recorded_at=receipt.captured_at, row_count=receipt.row_count, run_id=receipt.run_id,
            snapshot_artifact_id=receipt.snapshot_artifact_id, sha256=receipt.sha256,
            schema_matches=same_schema, captured_values_match=same,
        )
        with store._connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            load(key, context)
            db.execute("INSERT INTO analysis_plan_runs VALUES (?,?,?,?)",
                       (key.plan_id, outcome.database_id, outcome.recorded_at, outcome.model_dump_json()))
        return PlanResult(receipt=receipt, outcome=outcome)

    read, write = ("filesystem_read",), ("filesystem_read", "filesystem_write")
    return (
        operation("datasets.plans.save", PlanCreate, FrozenPlan, save, write),
        operation("datasets.plans.list", PlanListRequest, PlanList, listing, read),
        operation("datasets.plans.open", PlanKey, PlanDetail, detail, read),
        operation("datasets.plans.rerun", PlanRun, PlanResult, rerun, write),
    )
