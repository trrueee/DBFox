"""Private Feishu conversations share the Pi session and existing task scheduler."""

from __future__ import annotations

import json
import logging
import re
import subprocess
import time
from pathlib import Path
from threading import Event, Thread
from uuid import uuid4

from sqlalchemy import select

from engine import continuing, feishu_cli as cli
from engine.agent.approval import ApprovalConflict
from engine.agent.repositories.approval import ApprovalRepository
from engine.agent.question import QuestionAnswer, QuestionConflict
from engine.agent.repositories.question import QuestionRepository
from engine.agent.repositories.run import RunRepository
from engine.agent.repositories.session import SessionRepository
from engine.agent.repositories.write_transaction import begin_agent_write
from engine.agent.resource_refs import resource_refs_for_run
from engine.json_codec import canonical_dumps as encode, load_object, load_array
from engine.models import (
    AgentApproval,
    AgentMessage,
    AgentQuestionRequest,
    AgentRun,
    ContinuingTask,
    FeishuExchange,
    FeishuLink,
)


def settings(link):
    return dict(load_object(link.settings), app=link.app, id=link.id, session=link.session_id)


def checked(db, link, snapshot, run=None):
    if not link:
        raise ValueError("Disconnected")
    origin = db.get(AgentRun, link.origin)
    if (
        not origin
        or origin.status != "completed"
        or continuing.permissions(db, run or origin, snapshot) != load_object(link.scope)
    ):
        raise ValueError("Scope changed")
    return settings(link)


def for_run(db, run, snapshot):
    key = load_object(run.request_json).get("feishu_link")
    if key:
        link = db.get(FeishuLink, key)
        if not link or link.session_id != run.session_id or run.cancel_requested:
            raise ValueError("Revoked")
        return checked(db, link, snapshot, run)
    return None


def foreground(db, run, snapshot):
    if run.cancel_requested or run.status != "running":
        return None
    link = db.scalar(select(FeishuLink).where(FeishuLink.session_id == run.session_id))
    if link:
        try:
            return checked(db, link, snapshot, run)
        except ValueError:
            return None
    return None


def bind(db, snapshot, session, profile, app, peer, incoming, replies, document, tasks):
    begin_agent_write(db)
    origin = db.scalar(
        select(AgentRun)
        .where(
            AgentRun.session_id == session,
            AgentRun.status == "completed",
        )
        .order_by(AgentRun.session_sequence.desc())
        .limit(1)
    )
    if (
        not origin
        or (replies or document)
        and not incoming
        or db.scalar(
            select(FeishuLink.id).where((FeishuLink.session_id == session) | (FeishuLink.app == app))
        )
    ):
        raise ValueError("Complete a conversation or remove existing binding first")
    scope = continuing.permissions(db, origin, snapshot)
    grants = {}
    for key in tasks:
        task = db.get(ContinuingTask, key)
        if (
            not task
            or task.session_id != session
            or task.status != "scheduled"
            or load_object(task.scope) != scope
        ):
            raise ValueError("Unavailable schedule")
        grants[key] = task.origin
    link = FeishuLink(
        id=uuid4().hex,
        session_id=session,
        app=app,
        origin=origin.id,
        since=time.time(),
        scope=encode(scope),
        settings=encode(
            dict(
                profile=profile,
                peer=peer,
                incoming=incoming,
                replies=replies,
                document=document,
                tasks=grants,
            )
        ),
    )
    db.add(link)
    db.flush()
    return link


def revoke(db, key):
    begin_agent_write(db)
    link = db.get(FeishuLink, key)
    if not link:
        raise ValueError("Unknown link")
    for run in db.scalars(
        select(AgentRun).where(
            AgentRun.session_id == link.session_id,
            AgentRun.status.not_in(continuing.TERMINAL),
        )
    ):
        if load_object(run.request_json).get("feishu_link") == key:
            RunRepository(db).request_cancel(run_id=run.id, conversation_id=link.session_id)
    db.delete(link)
    return link.session_id


def exchange(link, key, run=None, body=None):
    return FeishuExchange(
        link_id=link.id,
        key=key,
        run_id=run,
        body=body,
        created=time.time(),
        state="pending" if body else "watch" if run else "received",
    )


def task_notice(db, task, run, text):
    link = db.scalar(select(FeishuLink).where(FeishuLink.session_id == task.session_id))
    if link and settings(link)["tasks"].get(task.id) == task.origin:
        db.add(exchange(link, "task:" + run.id, run.id, text))


def record_write(db, snapshot, link, run_id, signature, completed):
    begin_agent_write(db)
    run = db.get(AgentRun, run_id)
    if foreground(db, run, snapshot) != link:
        raise ValueError("Revoked")
    key = f"write:{run_id}:{signature}"
    item = db.get(FeishuExchange, (link["id"], key))
    if completed and item:
        item.state = "sent"
    elif not completed and not item:
        db.add(
            FeishuExchange(link_id=link["id"], key=key, state="uncertain", run_id=run_id, created=time.time())
        )
    else:
        raise cli.Unavailable("本次请求已经尝试相同写操作，请核对飞书，禁止重复执行。")


def owns(db, link, run_id):
    run = db.get(AgentRun, run_id)
    if not run or run.session_id != link.session_id:
        return False
    request = load_object(run.request_json)
    if request.get("feishu_link") == link.id:
        return True
    task_id = request.get("continuing_task")
    if task_id and task_id in settings(link)["tasks"]:
        task = db.get(ContinuingTask, task_id)
        return bool(task and task.origin == settings(link)["tasks"][task_id] and task.status != "cancelled")
    return False


def receive(db, key, kind, event, snapshot):
    """Dedup and admission/clarification are one SQLite transaction."""
    begin_agent_write(db)
    link = db.get(FeishuLink, key)
    if not link or event.get("type") != kind:
        return
    cfg = settings(link)
    if not cfg["incoming"]:
        return
    if kind == cli.MESSAGE:
        if (
            event.get("sender_type") != "user"
            or event.get("chat_type") != "p2p"
            or event.get("message_type") != "text"
            or event.get("sender_id") != cfg["peer"]
            or not re.fullmatch(r"oc_[\w-]+", event.get("chat_id", ""))
        ):
            return
        external = event["message_id"]
        stamp = event["create_time"]
        content = event["content"].strip()
    elif (
        kind == cli.COMMENT
        and cfg["document"]
        and event.get("app_id") == link.app
        and event.get("file_token") == cfg["document"]
        and event.get("from_open_id") == cfg["peer"]
    ):
        external = event["event_id"]
        stamp = event["timestamp"]
        content = "关注的飞书文档有本人评论，请按原对话目标检查。文档 " + cfg["document"]
    else:
        return
    if (
        not content
        or len(content) > 20000
        or int(stamp) < link.since * 1000
        or not re.fullmatch(r"[\w-]{1,160}", external)
    ):
        return
    receipt = kind + ":" + external
    if db.get(FeishuExchange, (key, receipt)):
        return
    checked(db, link, snapshot)
    item = exchange(link, receipt)
    db.add(item)
    if content == "/tasks":
        # Only task bindings approved for this exact plan, never goals or private working notes.
        lines = []
        for key, origin in cfg["tasks"].items():
            task = db.get(ContinuingTask, key)
            if (not task or task.origin != origin or task.session_id != link.session_id
                    or task.scope != link.scope or task.status == "cancelled"):
                continue
            status = load_object(task.progress).get("waiting") or task.status
            due = time.strftime(" · %Y-%m-%d %H:%M", time.localtime(task.due)) if (
                task.status == "scheduled" and task.due) else ""
            lines.append(f"{key[:8]} · {status}{due}")
        item.state = "pending"
        item.body = ("已绑定任务（DBFox 本机时间）\n" + "\n".join(lines))[:3000] if lines else "没有已绑定的任务。"
        return
    if content == "/status":
        active = db.scalar(
            select(AgentRun.status).where(
                AgentRun.session_id == link.session_id, AgentRun.status.not_in(continuing.TERMINAL)
            )
        )
        item.state, item.body = "pending", "DBFox 当前对话 · " + (active or "空闲")
        return
    if content.startswith("/deny "):
        approval = db.get(AgentApproval, content[6:].strip())
        if approval and approval.session_id == link.session_id and owns(db, link, approval.run_id):
            try:
                ApprovalRepository(db).resolve(
                    approval_id=approval.id,
                    expected_version=approval.version,
                    approved=False,
                    actor="user",
                    note="飞书本人私聊拒绝",
                )
                return link.session_id
            except ApprovalConflict:
                pass
        item.state, item.body = "pending", "审批不存在或已变化，请在 DBFox 核对。"
        return
    if content.startswith("/answer "):
        qid, _, answer = content[8:].partition(" ")
        question = db.get(AgentQuestionRequest, qid)
        if question and answer and question.session_id == link.session_id and owns(db, link, question.run_id):
            values = [o["value"] for o in load_array(question.options_json)]
            response = (
                QuestionAnswer(selected_value=answer) if answer in values else QuestionAnswer(text=answer)
            )
            try:
                QuestionRepository(db).resolve(
                    question_id=qid, expected_version=question.version, answer=response, actor="user"
                )
                return link.session_id
            except QuestionConflict:
                pass
        item.state, item.body = "pending", "问题已变化或答案不适用，请在 DBFox 中核对。"
        return
    if content.startswith("/"):
        item.state, item.body = "pending", "可用 /status、/answer 和 /deny。敏感操作只能在 DBFox 中批准。"
        return
    origin = db.get(AgentRun, link.origin)
    model = load_object(origin.request_json)
    prompt = "飞书私聊 · " + content
    admission = SessionRepository(db).admit(
        session_id=link.session_id,
        resource_refs=resource_refs_for_run(db, origin),
        content=prompt,
        idempotency_key="fs:" + key + ":" + external,
        llm_credential_id=origin.llm_credential_id,
        api_base=origin.api_base,
        model_name=origin.model_name,
        request_payload={
            **{
                k: model[k]
                for k in ("provider", "pi_provider", "thinking_level", "model_digest")
                if k in model
            },
            "content": prompt,
            "delivery_mode": "queue",
            "feishu_link": key,
        },
        workspace_context={"feishu": {"event": kind, "id": external, "reply_to": event.get("reply_to")}},
    )
    item.run_id, item.state = admission.run_id, "watch"
    return link.session_id


def collect(db, link):
    cfg = settings(link)
    watched = select(FeishuExchange).where(FeishuExchange.link_id == link.id, FeishuExchange.state == "watch")
    for item in db.scalars(watched):
        run = db.get(AgentRun, item.run_id)
        if run and run.status not in continuing.TERMINAL:
            continue
        item.body = "请求未完成，请在 DBFox 查看。"
        if run and run.status == "completed":
            item.body = "分析已完成，请在 DBFox 查看。"
            if cfg["replies"]:
                message = db.get(AgentMessage, run.assistant_message_id)
                if message and message.content and "```" not in message.content:
                    item.body = message.content[:3000]
        item.state = "pending"
    for run in db.scalars(
        select(AgentRun).where(
            AgentRun.session_id == link.session_id,
            AgentRun.status.in_(("waiting_input", "waiting_approval")),
        )
    ):
        if not owns(db, link, run.id):
            continue
        question = db.scalar(
            select(AgentQuestionRequest).where(
                AgentQuestionRequest.run_id == run.id, AgentQuestionRequest.status == "pending"
            )
        )
        if question:
            receipt = "question:" + question.id
            body = "请在 DBFox 补充信息。"
            if cfg["replies"]:
                choices = " ".join(o["value"] + "=" + o["label"] for o in load_array(question.options_json))
                body = f"{question.question[:1200]}\n{choices[:800]}\n请回复 /answer {question.id} 答案"
        else:
            approval = db.scalar(
                select(AgentApproval).where(AgentApproval.run_id == run.id, AgentApproval.status == "pending")
            )
            if not approval:
                continue
            receipt = "approval:" + approval.id
            body = "需要审批，请在 DBFox 核对并批准。"
            if cfg["incoming"]:
                body += f"如需拒绝，请回复 /deny {approval.id}"
        if not db.get(FeishuExchange, (link.id, receipt)):
            db.add(exchange(link, receipt, run.id, body))


class Office:
    """Supervise CLI event streams independently of the Pi host lifetime."""

    def __init__(self, factory, coordinator, snapshot):
        self.factory, self.coordinator, self.snapshot = factory, coordinator, snapshot
        self.stop_event = Event()
        self.workers = {}
        self.ready = set()
        self.children = {}
        self.errors = set()
        self.thread = Thread(target=self.loop, daemon=True, name="feishu")

    def stop(self):
        self.stop_event.set()
        self.thread.join(timeout=4)
        for child in list(self.children.values()):
            if child.poll() is None:
                child.terminate()

    def disconnect(self, key):
        for (owner, _), child in list(self.children.items()):
            if owner == key and child.poll() is None:
                child.terminate()

    def loop(self):
        while not self.stop_event.wait(3):
            try:
                with self.factory() as db:
                    links = [settings(row) for row in db.scalars(select(FeishuLink))]
                for link in links:
                    kinds = [cli.MESSAGE] if link["incoming"] else []
                    if link["document"]:
                        kinds.append(cli.COMMENT)
                    if link["tasks"] or link["incoming"]:
                        kinds.append("delivery")
                    for kind in kinds:
                        slot = link["id"], kind
                        if slot not in self.workers or not self.workers[slot].is_alive():
                            worker = Thread(target=self.worker, args=slot, daemon=True)
                            self.workers[slot] = worker
                            worker.start()
                self.workers = {k: v for k, v in self.workers.items() if v.is_alive()}
            except Exception as exc:
                logging.getLogger(__name__).warning("Feishu unavailable (%s)", type(exc).__name__)

    def worker(self, key, kind):
        while not self.stop_event.is_set():
            try:
                with self.factory() as db:
                    link = db.get(FeishuLink, key)
                    if not link:
                        return
                    cfg = checked(db, link, self.snapshot)
                if kind == "delivery":
                    self.deliver(key)
                    self.errors.discard((key, kind))
                    self.stop_event.wait(3)
                else:
                    cli.verify(cfg, True)
                    self.listen(cfg, kind)
                    self.stop_event.wait(15)
            except Exception as exc:
                logging.getLogger(__name__).warning("Feishu %s unavailable (%s)", kind, type(exc).__name__)
                self.errors.add((key, kind))
                self.stop_event.wait(20)

    def listen(self, cfg, kind):
        binary = cli.executable()
        key = cfg["id"]
        slot = key, kind
        with subprocess.Popen(
            [binary, "--profile", cfg["profile"], "event", "consume", kind, "--as", "bot"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=Path(binary).parent,
            **cli.options(),
        ) as child:
            self.children[slot] = child

            def diagnostics():
                for line in child.stderr:
                    if line.strip() == ("[event] ready event_key=" + kind).encode():
                        self.ready.add(slot)
                        self.errors.discard(slot)

            reader = Thread(target=diagnostics, daemon=True)
            reader.start()
            try:
                with self.factory() as db:
                    if not db.get(FeishuLink, key) or self.stop_event.is_set():
                        return
                for line in child.stdout:
                    if self.stop_event.is_set():
                        break
                    try:
                        event = json.loads(line)
                        if not isinstance(event, dict):
                            continue
                        if kind == cli.MESSAGE and (
                            event.get("chat_type") != "p2p" or event.get("sender_id") != cfg["peer"]
                        ):
                            continue
                        cli.verify(cfg, True)
                        with self.factory.begin() as db:
                            session = receive(db, key, kind, event, self.snapshot)
                        if session:
                            self.coordinator.wake(session)
                    except (ValueError, KeyError, AttributeError, TypeError):
                        self.errors.add(slot)
            finally:
                if child.poll() is None:
                    child.terminate()
                reader.join(timeout=2)
                self.ready.discard(slot)
                self.children.pop(slot, None)
                self.errors.add(slot)

    def deliver(self, key):
        with self.factory.begin() as db:
            begin_agent_write(db)
            link = db.get(FeishuLink, key)
            cfg = checked(db, link, self.snapshot)
            collect(db, link)
            db.flush()
            item = db.scalar(
                select(FeishuExchange)
                .where(
                    FeishuExchange.link_id == key,
                    FeishuExchange.state == "pending",
                )
                .order_by(FeishuExchange.created)
                .limit(1)
            )
            if item is None:
                return
            receipt = item.key
        cli.verify(cfg, True)
        with self.factory.begin() as db:
            begin_agent_write(db)
            link = db.get(FeishuLink, key)
            checked(db, link, self.snapshot)
            item = db.get(FeishuExchange, (key, receipt))
            if self.stop_event.is_set() or not item or item.state != "pending":
                return
            if item.run_id and not owns(db, link, item.run_id):
                item.state, item.body = "revoked", None
                return
            if receipt.startswith(("question:", "approval:")):
                model = AgentQuestionRequest if receipt.startswith("question:") else AgentApproval
                interaction = db.get(model, receipt.split(":", 1)[1])
                if not interaction or interaction.status != "pending":
                    item.state, item.body = "obsolete", None
                    return
            body = item.body
            # Commit before transport. A crash after send is ambiguous, never replay.
            item.state, item.body = "uncertain", None
        if self.stop_event.is_set():
            return
        cli.send(cfg, receipt, body)
        with self.factory.begin() as db:
            item = db.get(FeishuExchange, (key, receipt))
            if item:
                item.state, item.body = "sent", None
