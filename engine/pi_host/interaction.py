"""Desktop transport for live Pi UI confirmations. Nothing survives the requesting host."""
from dataclasses import dataclass, field
from threading import Event, Lock
from uuid import uuid4

from pydantic import BaseModel


class PiConfirmation(BaseModel):
    id: str
    title: str
    message: str


@dataclass
class _Prompt:
    request: PiConfirmation
    done: Event = field(default_factory=Event)
    accepted: bool = False


_lock = Lock()
_pending: dict[str, _Prompt] = {}


def current(run_id: str) -> PiConfirmation | None:
    with _lock:
        prompt = _pending.get(run_id)
        return prompt.request if prompt else None


def respond(run_id: str, prompt_id: str, accepted: bool) -> bool:
    with _lock:
        prompt = _pending.get(run_id)
        if not prompt or prompt.request.id != prompt_id or prompt.done.is_set():
            return False
        prompt.accepted = accepted
        prompt.done.set()
        return True


def confirm(run_id, host, event, *, cancelled=None):
    prompt = _Prompt(PiConfirmation(id=uuid4().hex, title=event["title"], message=event["message"]))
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
