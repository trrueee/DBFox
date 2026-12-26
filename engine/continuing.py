"""Persistent wake-ups. Pi still owns reasoning, tools and the conversation."""

from __future__ import annotations

import calendar
from concurrent.futures import ThreadPoolExecutor
import logging
import time
from datetime import datetime, timedelta
from threading import Event, Thread
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic_core import PydanticCustomError
from sqlalchemy import select

from engine.agent.repositories.resource_intent import ConversationResourceIntentRepository
from engine.agent.repositories.run import RunRepository
from engine.agent.repositories.session import SessionRepository
from engine.agent.repositories.tool import ToolInvocationRepository
from engine.agent.repositories.write_transaction import begin_agent_write
from engine.agent.resource_refs import resource_refs_for_run
from engine.dlc.api import DlcOperationContext
from engine.json_codec import canonical_dumps as encode, load_object
from engine.models import AgentRun, AgentSession, AgentSessionInput, ContinuingTask, Project
from engine.resource import ResourceScopeRef
from engine.runtime_composition import discover_run_resources

log = logging.getLogger(__name__)
TERMINAL = ("completed", "cancelled", "failed")
READS = {
    "schema_search",
    "schema_discover",
    "schema_list",
    "schema_inspect",
    "query_data",
    "sql_validate",
    "sql_execute_readonly",
    "result_inspect",
    "catalog_overview",
}


class Check(BaseModel):
    model_config = ConfigDict(extra="forbid")
    database: str = Field(min_length=1, max_length=256)
    sql: str = Field(min_length=1, max_length=50000)


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    goal: str = Field(min_length=1, max_length=4000)
    start: datetime | None = None
    delay_minutes: int | None = Field(None, ge=1, le=5256000)
    repeat: Literal["once", "interval", "daily", "weekly", "monthly"] = "once"
    minutes: int | None = Field(None, ge=1, le=5256000)
    until: datetime | None = None
    check: Check | None = None
    watch_files: bool = False
    files: list[str] = Field(default_factory=list, max_length=32)
    projections: dict[str, list[str]] = Field(default_factory=dict, max_length=32)
    folder: str | None = Field(None, max_length=512)
    notify: Literal["important", "always"] = "important"

    @model_validator(mode="after")
    def valid(self):
        if (self.start is None) == (self.delay_minutes is None):
            raise ValueError("Specify start or delay_minutes")
        if (self.repeat == "interval") != bool(self.minutes):
            raise ValueError("minutes only for intervals")
        if any(not path or len(path) > 512 for path in self.files):
            raise ValueError("Invalid file")
        for path, fields in self.projections.items():
            if (not path.endswith((".parquet", ".ipc", ".arrow")) or len(path) > 512
                    or any(p in ("", ".", "..") or not p.isprintable() for p in path.split("/"))
                    or any(c in path for c in ("\\", ":")) or path in self.files
                    or not 1 <= len(fields) <= 12 or len(set(fields)) != len(fields)
                    or any(not f.strip() or not f.isprintable() or len(f) > 256 for f in fields)):
                raise ValueError("Specify an exact columnar file and distinct columns")
        if self.watch_files and not (self.files or self.projections):
            raise ValueError("File watch needs explicit sources")
        conditions = sum((self.check is not None, self.folder is not None, self.watch_files))
        if self.repeat == "once" and conditions:
            raise PydanticCustomError("once_polling", "Polling requires a repeat cadence")
        if conditions > 1:
            raise ValueError("Choose one condition")
        if self.start and self.until and self.start.timestamp() >= self.until.timestamp():
            raise ValueError("Invalid time range")
        return self


def next_due(plan: Plan, anchor: float, now: float) -> float | None:
    """Skip missed slots after one wake. Preserve wall clock and original month day."""
    if plan.repeat == "once":
        return None
    if now < anchor:
        return anchor
    if plan.minutes:
        step = plan.minutes * 60
        return anchor + (int((now - anchor) // step) + 1) * step
    start, local = datetime.fromtimestamp(anchor), datetime.fromtimestamp(now)
    if plan.repeat == "monthly":
        index = local.year * 12 + local.month - 1
        for month in (index, index + 1):
            year, m = divmod(month, 12)
            day = min(start.day, calendar.monthrange(year, m + 1)[1])
            candidate = start.replace(year=year, month=m + 1, day=day).timestamp()
            if candidate > now:
                return candidate
    days = 7 if plan.repeat == "weekly" else 1
    candidate = start + timedelta(days=((local.date() - start.date()).days // days) * days)
    if candidate.timestamp() <= now:
        candidate += timedelta(days=days)
    return candidate.timestamp()


def permissions(db, run, snapshot):
    session = db.get(AgentSession, run.session_id)
    if not session or session.archived_at or session.deleted_at or not session.project_id:
        raise ValueError("Inactive conversation")
    project = db.get(Project, session.project_id)
    if not project or project.status != "active":
        raise ValueError("Inactive project")
    intents = ConversationResourceIntentRepository(db).list(run.session_id)
    available = discover_run_resources(db, run.id, snapshot)
    return dict(
        project=session.project_id,
        # context_epoch also changes on ordinary Pi memory and compaction writes.
        intents=sorted([[i.kind, i.id] for i in intents]),
        resources=sorted([[r.kind, r.id, str(r.version)] for r in available]),
    )


def touch(task, now):
    task.revision += 1
    task.updated = now


def describe(task):
    state = load_object(task.progress)
    return dict(
        notified_run=state.get("notified_run"),
        waiting=state.get("waiting"),
        review=state.get("review_sql"),
        id=task.id,
        session=task.session_id,
        plan=load_object(task.definition),
        status=task.status,
        due=task.due,
        revision=task.revision,
        notice=task.notice,
        run=task.run_id,
        last=state.get("last"),
        summary=state.get("summary"),
        handoff=state.get("handoff"),
        project=load_object(task.scope)["project"],
        project_name=state.get("project_name"),
        model=state["model"],
        resources=load_object(task.scope)["resources"],
        updated=task.updated,
    )


def authorized(db, run, snapshot):
    key = load_object(run.request_json).get("continuing_task")
    if not key:
        return None
    task = db.get(ContinuingTask, key)
    if (
        not task
        or task.run_id != run.id
        or task.session_id != run.session_id
        or task.status != "running"
        or permissions(db, run, snapshot) != load_object(task.scope)
    ):
        raise ValueError("Background grant revoked")
    return task


def read_source(db, run_id, args, snapshot):
    run = db.get(AgentRun, run_id)
    task = authorized(db, run, snapshot)
    if not task or run.status != "running" or run.cancel_requested:
        raise ValueError("Not an approved source")
    scope = load_object(task.scope)
    plan = Plan.model_validate_json(task.definition)
    path = args["path"]
    if path in plan.projections:
        name = "files.page"
        page = args.get("page", 1)
        if (page != 1 and not args.get("version")) or args.get("offset") or args.get("sha256"):
            raise ValueError("Continue with page and version")
        params = dict(fields=plan.projections[path], page=page, page_size=20, version=args.get("version"))
    elif path in plan.files and not args.get("page") and not args.get("version"):
        name = "files.read"
        params = dict(offset=args.get("offset", 0))
    else:
        raise ValueError("Not an approved source")
    generation = next(v for k, _, v in scope["resources"] if k == "dbfox.workspace.root")
    spec = snapshot.get_operation("dbfox.workspace", name).spec
    context = DlcOperationContext("dbfox.workspace", name, project_id=scope["project"])
    request = spec.input_model.model_validate(dict(path=path, binding_generation=generation, **params))
    output = spec.handler(request, context)
    if name == "files.page":
        return dict(path=path, page=page, page_size=20, **output.model_dump(mode="json"))
    if args.get("sha256") and args["sha256"] != output.sha256:
        raise ValueError("File changed")
    return output.model_dump(mode="json")


def manage(db, run_id, args, snapshot):
    """Pi can propose work. Only a desktop decision can activate a schedule."""
    if args["action"] == "read":
        return read_source(db, run_id, args, snapshot)
    begin_agent_write(db)
    run = db.get(AgentRun, run_id)
    if not run or run.cancel_requested or run.status != "running":
        raise ValueError("Inactive run")
    own = authorized(db, run, snapshot)
    action = args["action"]
    now = time.time()
    if action == "list":
        if own:
            return [describe(own)]
        return [
            describe(t)
            for t in db.scalars(
                select(ContinuingTask).where(
                    ContinuingTask.session_id == run.session_id, ContinuingTask.status != "cancelled"
                )
            )
        ]
    if own:
        if action == "report" and not args.get("summary"):
            raise ValueError("A report needs a summary")
        if action not in ("report", "finish", "pause", "defer", "handoff"):
            raise ValueError("Cannot change background scope")
        state = load_object(own.progress)
        if action == "handoff":
            note = args.get("note")
            if not isinstance(note, str) or len(note) > 1600 or args.get("summary"):
                raise ValueError("Use note for a quiet handoff")
            state["pending_handoff"] = note.strip()
        if action == "defer":
            until = datetime.fromisoformat(args["until"]).timestamp()
            if until <= now or Plan.model_validate_json(own.definition).repeat == "once":
                raise ValueError("Only recurring tasks may skip future occurrences")
            state["defer"] = until
        if action in ("finish", "pause"):
            state["outcome"] = action
        if args.get("summary"):
            state["report"] = args["summary"][:800]
        own.progress = encode(state)
        touch(own, now)
        return {"recorded_for": own.id}
    task = db.get(ContinuingTask, args["id"]) if args.get("id") else None
    if args.get("id") and (
        not task or task.session_id != run.session_id or task.status in ("running", "cancelled")
    ):
        raise ValueError("Task unavailable")
    if action == "propose":
        plan = Plan.model_validate(args["plan"])
        scope = permissions(db, run, snapshot)
        if plan.check and not any(
            k == "dbfox.data.database" and i == plan.check.database for k, i, _ in scope["resources"]
        ):
            raise ValueError("Unknown database")
        if (plan.files or plan.projections or plan.folder is not None) and not any(
            k == "dbfox.workspace.root" for k, _, _ in scope["resources"]
        ):
            raise ValueError("Project folder required")
        if not task:
            task = ContinuingTask(id=uuid4().hex, session_id=run.session_id, revision=0)
        task.origin, task.definition, task.scope = (
            run.id,
            plan.model_dump_json(exclude_none=True),
            encode(scope),
        )
        task.progress = encode(
            {"model": run.model_name, "project_name": db.get(Project, scope["project"]).name}
        )
        task.status, task.notice, task.due, task.run_id = (
            "proposed",
            "请确认持续任务及后台读取范围",
            None,
            None,
        )
    elif task and task.status not in TERMINAL and action in ("pause", "cancel"):
        task.status = "paused" if action == "pause" else "cancelled"
        state = load_object(task.progress)
        state.pop("approval", None)
        task.progress = encode(state)
        task.notice = None
    else:
        raise ValueError("Unsupported action")
    touch(task, now)
    db.add(task)
    return describe(task)


class Scheduler:
    def __init__(self, factory, coordinator, snapshot):
        self.factory, self.coordinator, self.snapshot = factory, coordinator, snapshot
        self.closed = Event()
        self.thread = Thread(target=self.loop, name="continuing-work", daemon=True)
        self.probes = {}
        self.pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="task-check")
        self.pending = {}

    def stop(self):
        self.closed.set()
        for cancel in list(self.probes.values()):
            cancel()
        self.thread.join(timeout=5)
        self.pool.shutdown(wait=False, cancel_futures=True)

    def loop(self):
        while not self.closed.wait(3):
            try:
                with self.factory() as db:
                    ids = list(
                        db.scalars(
                            select(ContinuingTask.id)
                            .where(
                                (ContinuingTask.status == "running")
                                | (
                                    (ContinuingTask.status == "scheduled")
                                    & (ContinuingTask.due <= time.time())
                                )
                            )
                            .order_by(ContinuingTask.due)
                        )
                    )
                self.pending = {key: f for key, f in self.pending.items() if not f.done()}
                for key in ids:
                    if self.closed.is_set():
                        return
                    if key not in self.pending:
                        self.pending[key] = self.pool.submit(self.dispatch, key)
            except Exception as exc:
                log.warning("Schedule unavailable (%s)", type(exc).__name__)

    def dispatch(self, key):
        if self.closed.is_set():
            return
        try:
            self.tick(key, time.time())
        except Exception as exc:
            log.warning("Task %s unavailable (%s)", key, type(exc).__name__)

    def decide(self, key, revision, action):
        now = time.time()
        invocations = ()
        with self.factory() as db:
            begin_agent_write(db)
            task = db.get(ContinuingTask, key)
            if not task or task.revision != revision:
                raise ValueError("Stale decision")
            session = task.session_id
            if action == "ack":
                task.notice = None
            elif action in ("pause", "cancel") and task.status not in TERMINAL:
                if task.status == "running":
                    run = db.get(AgentRun, task.run_id)
                    if run and run.status == "completed" and action == "pause":
                        # The final answer won the race. Advance the schedule before pausing so
                        # resuming never repeats an already delivered one-shot.
                        self.settle(db, task, now, commit=False)
                        if task.status == "completed":
                            db.commit()
                            return
                    if run and run.status not in TERMINAL:
                        RunRepository(db).request_cancel(run_id=task.run_id, conversation_id=session)
                        invocations = ToolInvocationRepository(db).running_invocations_for_run(
                            run_id=task.run_id
                        )
                state = load_object(task.progress)
                state.pop("waiting", None)
                state.pop("approval", None)
                task.progress = encode(state)
                task.status = "cancelled" if action == "cancel" else "paused"
                task.notice = None
            elif action == "start" and task.status in ("proposed", "paused", "blocked"):
                origin = db.get(AgentRun, task.origin)
                if (
                    not origin
                    or origin.status != "completed"
                    or permissions(db, origin, self.snapshot) != load_object(task.scope)
                ):
                    raise ValueError("Origin unavailable")
                plan = Plan.model_validate_json(task.definition)
                state = load_object(task.progress)
                anchor = state.setdefault(
                    "anchor", plan.start.timestamp() if plan.start else now + 60 * plan.delay_minutes
                )
                task.due = task.due if task.due is not None else anchor
                if plan.until and max(now, task.due) >= plan.until.timestamp():
                    raise ValueError("Expired")
                for name in ("report", "outcome", "defer", "waiting", "pending_handoff"):
                    state.pop(name, None)
                if state.pop("review_sql", None):
                    state["approval"] = state.pop("challenge")
                if (plan.folder is not None or plan.watch_files) and "baseline" not in state:
                    task.due = now
                task.progress = encode(state)
                task.status, task.notice = "scheduled", None
            else:
                raise ValueError("Invalid action")
            touch(task, now)
            db.commit()
        if action in ("pause", "cancel"):
            cancel = self.probes.get(key)
            if cancel:
                cancel()
            self.coordinator.cancel_invocations(invocations)
            self.coordinator.wake(session)

    def probe(self, task, plan, state):
        scope = load_object(task.scope)

        def invoke(owner, name, args):
            spec = self.snapshot.get_operation(owner, name).spec
            event = Event()
            invocation = "check_" + uuid4().hex

            def cancel():
                event.set()
                if spec.cancel:
                    spec.cancel(invocation)

            self.probes[task.id] = cancel
            try:
                with self.factory() as db:
                    current = db.get(ContinuingTask, task.id)
                    if (
                        self.closed.is_set()
                        or not current
                        or current.status != "scheduled"
                        or current.revision != task.revision
                    ):
                        raise ValueError("Revoked")
                context = DlcOperationContext(
                    owner,
                    name,
                    project_id=scope["project"],
                    invocation_id=invocation,
                    is_cancelled=lambda: event.is_set() or self.closed.is_set(),
                )
                return spec.handler(spec.input_model.model_validate(args), context)
            finally:
                self.probes.pop(task.id, None)

        if plan.watch_files:
            generation = next(v for k, _, v in scope["resources"] if k == "dbfox.workspace.root")
            files = {
                path: invoke(
                    "dbfox.workspace", "files.read", dict(path=path, binding_generation=generation, limit=1)
                ).sha256
                for path in plan.files
            }
            if plan.projections:
                kind = "dbfox.workspace.root"
                resolver = next(r.resolver for r in self.snapshot.resource_resolvers if r.kind == kind)
                folder = resolver(ResourceScopeRef(kind=kind, id=scope["project"], version=generation))
                for path in plan.projections:
                    with folder.analytical_file(path) as (_, version):
                        files[path] = version
            old = state.get("baseline")
            state["baseline"] = files
            if old is None or old == files:
                return False
            state["changes"] = {"modified": [path for path in files if old.get(path) != files[path]]}
            return True
        if plan.folder is not None:
            generation = next(v for k, _, v in scope["resources"] if k == "dbfox.workspace.root")
            listing = invoke("dbfox.workspace", "files.list", dict(path=plan.folder, binding_generation=generation))
            if listing.truncated:
                raise ValueError("Incomplete directory")
            names = sorted(e.name for e in listing.entries if not e.is_dir)
            old = state.get("baseline")
            state["baseline"] = names
            if old is None or old == names:
                return False
            state["changes"] = {}
            for label, change in (("added", set(names) - set(old)), ("removed", set(old) - set(names))):
                state["changes"][label] = {"count": len(change), "examples": sorted(change)[:12]}
            return True
        if plan.check:
            version = next(
                v for k, i, v in scope["resources"] if k == "dbfox.data.database" and i == plan.check.database
            )
            result = invoke(
                "dbfox.data",
                "query.application",
                dict(
                    database_id=plan.check.database,
                    resource_version=version,
                    sql=plan.check.sql,
                    fields=["ready"],
                    approval=state.get("approval"),
                ),
            )
            if result.review_sql:
                state.update(review_sql=result.review_sql, challenge=result.fingerprint)
                return False
            if len(result.rows) != 1 or result.rows[0]["ready"] not in (True, False):
                raise ValueError("Expected one ready flag")
            return bool(result.rows[0]["ready"])
        return True

    @staticmethod
    def schedule(task, plan, state, now):
        task.due = next_due(plan, state["anchor"], now)
        if state.get("defer") and task.due:
            task.due = next_due(plan, state["anchor"], max(now, state.pop("defer") - 0.001))
        if task.due is None or (plan.until and task.due >= plan.until.timestamp()):
            task.status, task.due = "completed", None
        else:
            task.status = "scheduled"

    def settle(self, db, task, now, *, commit=True):
        run = db.get(AgentRun, task.run_id)
        state = load_object(task.progress)
        if run and run.status not in TERMINAL:
            waiting = run.status if run.status in ("waiting_approval", "waiting_input") else None
            if state.get("waiting") == waiting:
                return
            state["waiting"] = waiting
            task.notice = {"waiting_approval": "等待操作审批", "waiting_input": "等待你补充信息"}.get(waiting)
        elif not run or run.status != "completed" or run.cancel_requested:
            state.pop("waiting", None)
            task.status, task.notice = "blocked", "执行中断，请检查原对话后决定是否重试"
            if run:
                from engine.feishu import task_notice
                task_notice(db, task, run, task.notice)
        else:
            plan = Plan.model_validate_json(task.definition)
            state["last"] = run.id
            if "pending_handoff" in state:
                state["handoff"] = state.pop("pending_handoff") or None
            state.pop("changes", None)
            outcome = state.pop("outcome", None)
            report = state.pop("report", None)
            if state.pop("waiting", None):
                task.notice = None
            if report:
                state["summary"] = report
            self.schedule(task, plan, state, now)
            if outcome == "finish":
                task.status, task.due = "completed", None
            if outcome == "pause":
                state.pop("approval", None)
                task.status = "paused"
            if report or outcome == "pause" or plan.notify == "always":
                state["notified_run"] = run.id
                task.notice = report or ("需要你继续处理" if outcome == "pause" else "工作已完成")
                from engine.feishu import task_notice
                task_notice(db, task, run, task.notice)
        task.progress = encode(state)
        touch(task, now)
        if commit:
            db.commit()

    def tick(self, key, now):
        with self.factory() as db:
            task = db.get(ContinuingTask, key)
            if not task:
                return
            if task.status == "running":
                db.rollback()
                begin_agent_write(db)
                task = db.get(ContinuingTask, key)
                if task and task.status == "running":
                    self.settle(db, task, now)
                return
            if task.status != "scheduled" or task.due > now:
                return
            revision = task.revision
            plan, state = Plan.model_validate_json(task.definition), load_object(task.progress)
            if db.scalar(
                select(AgentRun.id)
                .where(AgentRun.session_id == task.session_id, AgentRun.status.not_in(TERMINAL))
                .limit(1)
            ):
                return
            expected = load_object(task.scope)
            db.expunge(task)
        error = None
        expired = plan.until and now >= plan.until.timestamp()
        try:
            with self.factory() as db:
                origin = db.get(AgentRun, task.origin)
                if (
                    not origin
                    or origin.status != "completed"
                    or permissions(db, origin, self.snapshot) != expected
                ):
                    raise PermissionError()
            # A failed or interrupted wake must not consume a file event. Only
            # retry it after the user explicitly resumes the blocked task.
            ready = not expired and (bool(state.get("changes")) or self.probe(task, plan, state))
        except PermissionError:
            error = "授权范围变化或需要人工审批，请在原对话中重新确认"
        except Exception:
            error = "条件检查失败，请检查数据源、目录或查询后重试"
        if self.closed.is_set():
            return
        with self.factory() as db:
            begin_agent_write(db)
            task = db.get(ContinuingTask, key)
            if not task or task.status != "scheduled" or task.revision != revision:
                return
            if db.scalar(
                select(AgentRun.id)
                .where(AgentRun.session_id == task.session_id, AgentRun.status.not_in(TERMINAL))
                .limit(1)
            ):
                return
            if error:
                task.status, task.notice = "blocked", error
            elif state.get("review_sql"):
                task.progress = encode(state)
                task.status, task.notice = "blocked", "条件查询需要额外审批，请核对校验后的语句"
            elif expired:
                task.status, task.due, task.notice = "completed", None, "已到结束时间"
            elif not ready:
                self.schedule(task, plan, state, now)
                task.progress = encode(state)
                if task.status == "completed":
                    task.notice = "已到结束时间，未触发新的分析"
            else:
                origin = db.get(AgentRun, task.origin)
                request = load_object(origin.request_json)
                model = {
                    k: request[k]
                    for k in ("provider", "pi_provider", "thinking_level", "model_digest")
                    if k in request
                }
                origin_input = db.get(AgentSessionInput, origin.input_id)
                work = load_object(origin_input.workspace_context_json).get("current_work")
                content = (
                    "持续任务本次已触发。现在执行已批准的工作，原计划中的等待时间已过。"
                    "请根据本次实际结果答复。答复仅留在原对话。若发现符合通知条件的重要事项，需用 continuing_work 的 report 动作提交不含敏感信息的 summary 才能发送发现摘要。\n原计划目标\n" + plan.goal
                )
                admission = SessionRepository(db).admit(
                    session_id=task.session_id,
                    resource_refs=resource_refs_for_run(db, origin),
                    content=content,
                    idempotency_key=f"task:{key}:{revision}",
                    llm_credential_id=origin.llm_credential_id,
                    api_base=origin.api_base,
                    model_name=origin.model_name,
                    request_payload={
                        **model,
                        "content": content,
                        "delivery_mode": "queue",
                        "continuing_task": key,
                    },
                    workspace_context={
                        "current_work": work,
                        "continuing": {
                            "id": key,
                            "scheduled": task.due,
                            "changes": state.get("changes"),
                            "previous": state.get("last"),
                            "summary": state.get("summary"),
                            "handoff": state.get("handoff"),
                            "plan": load_object(task.definition),
                        },
                    },
                )
                task.status, task.run_id = "running", admission.run_id
                task.progress = encode(state)
            touch(task, now)
            wake = task.session_id if task.status == "running" else None
            db.commit()
        if wake:
            self.coordinator.wake(wake)
