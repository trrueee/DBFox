"""Local desktop interaction for Pi's native AuthInteraction callbacks."""

import json
import tempfile
from threading import RLock, Thread, Timer
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, SecretStr

from engine.continuing import Plan
from engine.llm.config import LlmConfigurationError
from engine.pi_host import interaction
from engine.pi_host.auth import auth_process, providers, revoke, save

router = APIRouter(prefix="/pi")
_guard = RLock()
_logins: dict[str, "Login"] = {}


class LoginRequest(BaseModel):
    provider: str
    api_key: SecretStr | None = None


class Answer(BaseModel):
    answer: SecretStr


class LoginState(BaseModel):
    login_id: str
    status: Literal["pending", "prompt", "done", "failed"] = "pending"
    url: str | None = None
    message: str | None = None
    credential_id: str | None = None


class Login:
    def __init__(self, request: LoginRequest):
        self.state = LoginState(login_id=uuid4().hex)
        self.request = request
        self.process = None
        self.prompt = None
        self.timer = Timer(900, self.close)
        self.timer.daemon = True

    def close(self):
        with _guard:
            _logins.pop(self.state.login_id, None)
            self.timer.cancel()
            if self.process and self.process.poll() is None:
                self.process.kill()

    def send(self, data):
        self.process.stdin.write((json.dumps(data) + "\n").encode())
        self.process.stdin.flush()

    def answer(self, value):
        if self.prompt is None:
            raise HTTPException(409, "Pi is not waiting for input")
        self.send({"id": self.prompt, "value": value})
        self.prompt = None
        self.state.status = "pending"

    def run(self):
        provider = self.request.provider
        try:
            with tempfile.TemporaryDirectory() as directory, auth_process(directory) as child:
                try:
                    with _guard:
                        if self.state.login_id not in _logins:
                            return
                        self.process = child
                        self.send({"type": "login", "provider": provider,
                                   "auth": "api_key" if self.request.api_key else "oauth"})
                    for line in child.stdout:
                        frame = json.loads(line)
                        with _guard:
                            if self.state.login_id not in _logins:
                                return
                            if frame["type"] == "credential" and frame["provider"] == provider:
                                ref = save(provider, frame["credential"])
                                self.state = LoginState(login_id=self.state.login_id, status="done", credential_id=ref)
                                return
                            if frame["type"] == "notify":
                                event = frame["event"]
                                url = event.get("url") or event.get("verificationUri")
                                if url:
                                    self.state.url = url
                                text = event.get("instructions") or event.get("userCode") or event.get("message")
                                if text:
                                    self.state.message = text
                            elif frame["type"] == "prompt":
                                self.prompt = frame["id"]
                                item = frame["prompt"]
                                if self.request.api_key and item["type"] == "secret":
                                    self.answer(self.request.api_key.get_secret_value())
                                    self.request.api_key = None
                                else:
                                    self.state.status = "prompt"
                                    options = [o["id"] + " (" + o["label"] + ")" for o in item.get("options", [])]
                                    self.state.message = " ".join([item["message"], *options])
                            else:
                                break
                finally:
                    if child.poll() is None:
                        child.kill()
        except Exception:
            # Provider exceptions may contain OAuth codes or a callback URI.
            pass
        finally:
            with _guard:
                self.request.api_key = None
                if self.state.status != "done":
                    self.state = LoginState(login_id=self.state.login_id, status="failed")


def shutdown():
    with _guard:
        for login in list(_logins.values()):
            login.close()


class PiModel(BaseModel):
    provider: str
    id: str
    name: str


class PiCatalog(BaseModel):
    models: list[PiModel]
    api_key: list[str]
    oauth: list[str]


@router.get("/catalog", response_model=PiCatalog)
def catalog():
    directory = providers()
    return {"models": [{"provider": p, "id": m["id"], "name": m["name"]}
                       for p, info in directory.items() for m in info["models"]],
            "api_key": [p for p, info in directory.items() if "api_key" in info["auth"]],
            "oauth": [p for p, info in directory.items() if "oauth" in info["auth"]]}


@router.post("/login")
def start(request: LoginRequest) -> LoginState:
    method = "api_key" if request.api_key else "oauth"
    if method not in providers().get(request.provider, {}).get("auth", []):
        raise HTTPException(400, "Unsupported Pi authentication method")
    with _guard:
        login = Login(request)
        _logins[login.state.login_id] = login
        login.timer.start()
        Thread(target=login.run, daemon=True).start()
        return login.state.model_copy()


def lookup(login_id: str) -> Login:
    if login_id not in _logins:
        raise HTTPException(404, "Pi login expired")
    return _logins[login_id]


@router.get("/login/{login_id}")
def poll(login_id: str) -> LoginState:
    with _guard:
        return lookup(login_id).state.model_copy()


@router.post("/login/{login_id}")
def respond(login_id: str, payload: Answer) -> LoginState:
    with _guard:
        login = lookup(login_id)
        login.answer(payload.answer.get_secret_value())
        return login.state.model_copy()


@router.delete("/login/{login_id}")
def cancel(login_id: str):
    with _guard:
        lookup(login_id).close()


@router.delete("/credentials/{credential_id}")
def logout(credential_id: str):
    try:
        revoke(credential_id)
    except LlmConfigurationError:
        raise HTTPException(404, "Unknown Pi credential") from None


class PiDecision(BaseModel):
    accepted: bool
    observation: str | None = Field(default=None, min_length=1, max_length=24000)


@router.get("/confirm/{run_id}", operation_id="pi_confirmation")
def pi_confirmation(run_id: str) -> interaction.PiConfirmation | None:
    return interaction.current(run_id)


@router.post("/confirm/{run_id}/{prompt_id}", operation_id="pi_decide")
def pi_decide(run_id: str, prompt_id: str, body: PiDecision) -> bool:
    if not interaction.respond(run_id, prompt_id, body.accepted, body.observation):
        raise HTTPException(409, "Pi confirmation expired")
    return True


class TaskDecision(BaseModel):
    revision: int
    action: Literal["start", "pause", "cancel", "ack"]


class ContinuingTaskView(BaseModel):
    id: str
    session: str
    project: str
    project_name: str
    origin_status: str | None
    model: str | None
    revision: int
    status: Literal["proposed", "scheduled", "running", "blocked", "paused", "completed"]
    plan: Plan
    resources: list[list[str]]
    due: float | None
    updated: float
    notice: str | None
    review: str | None
    notified_run: str | None
    run: str | None
    last: str | None
    summary: str | None
    handoff: str | None = None
    waiting: str | None


@router.get("/tasks", operation_id="pi_tasks")
def pi_tasks(request: Request) -> list[ContinuingTaskView]:
    from sqlalchemy import select
    from engine.continuing import describe
    from engine.models import AgentRun, AgentSession, ContinuingTask

    with request.app.state.continuing.factory() as db:
        rows = db.execute(
            select(ContinuingTask, AgentRun.status)
            .join(AgentSession, AgentSession.id == ContinuingTask.session_id)
            .outerjoin(AgentRun, AgentRun.id == ContinuingTask.origin)
            .where(AgentSession.deleted_at.is_(None), ContinuingTask.status != "cancelled")
            .order_by(ContinuingTask.notice.is_(None), ContinuingTask.updated.desc())
        )
        return [ContinuingTaskView(**describe(task), origin_status=status) for task, status in rows]


@router.post("/tasks/{task_id}", operation_id="pi_task_decision")
def pi_task_decision(task_id: str, body: TaskDecision, request: Request) -> bool:
    try:
        request.app.state.continuing.decide(task_id, body.revision, body.action)
    except ValueError:
        raise HTTPException(409, "任务已变化、原请求未完成或授权已过期，请刷新或重新安排。") from None
    return True
