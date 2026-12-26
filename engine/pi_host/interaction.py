"""Desktop transport for live Pi UI confirmations. Nothing survives the requesting host."""
from dataclasses import dataclass, field
from threading import Event, Lock
from uuid import uuid4

from pydantic import BaseModel, Field


class PreviewAction(BaseModel):
    target: int | str
    value: str | None = None
    expect_text: str | None = Field(default=None, min_length=1, max_length=200)


class AppPreview(BaseModel):
    source: str
    width: int = Field(ge=320, le=1920)
    actions: list[PreviewAction]
    fixtures: str | None = Field(default=None, max_length=24000)


class PiConfirmation(BaseModel):
    id: str
    title: str
    message: str
    preview: AppPreview | None = None


@dataclass
class _Prompt:
    request: PiConfirmation
    done: Event = field(default_factory=Event)
    accepted: bool = False
    observation: str | None = None


_lock = Lock()
_pending: dict[str, _Prompt] = {}


def current(run_id: str) -> PiConfirmation | None:
    with _lock:
        prompt = _pending.get(run_id)
        return prompt.request if prompt else None


def respond(run_id: str, prompt_id: str, accepted: bool, observation: str | None = None) -> bool:
    with _lock:
        prompt = _pending.get(run_id)
        if not prompt or prompt.request.id != prompt_id or prompt.done.is_set():
            return False
        if (accepted and prompt.request.preview is not None) != (observation is not None):
            return False
        prompt.accepted = accepted
        prompt.observation = observation
        prompt.done.set()
        return True


def confirm(run_id, host, event, *, cancelled=None):
    prompt = _Prompt(PiConfirmation(id=uuid4().hex, title=event["title"], message=event["message"]))
    return _wait(run_id, host, prompt, cancelled)


def preview(run_id, host, event):
    prompt = _Prompt(PiConfirmation(id=uuid4().hex, title="试运行项目应用", message=event["message"],
                                    preview=AppPreview.model_validate(event)))
    if _wait(run_id, host, prompt, None):
        return {"untrusted_preview": prompt.observation}
    return {"error": "Preview declined or interrupted. Do not retry."}


def _wait(run_id, host, prompt, cancelled):
    with _lock:
        if run_id in _pending:
            return False
        _pending[run_id] = prompt
    try:
        while not prompt.done.wait(0.2):
            host.control.checkpoint()
            if host.closed.is_set() or (cancelled and cancelled()):
                return False
        host.control.checkpoint()
        return prompt.accepted and not host.closed.is_set() and not (cancelled and cancelled())
    finally:
        with _lock:
            _pending.pop(run_id, None)
