"""Opt-in boundary. The HTTP client never gets to choose an execution engine."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import os
import sys

from sqlalchemy import select
from sqlalchemy.orm import Session

from engine.agent.run import TERMINAL_RUN_STATUSES
from engine.agent.session import DeliveryMode
from engine.json_codec import load_object
from engine.models import AgentRun
from engine.resource import ResourceScopeRef

ENGINE_ID = "pi-readonly-v1"
DATABASE = "dbfox.data.database"


def workspace_profile(*, catalog: bool) -> bool:
    value = os.environ.get("DBFOX_PI_WORKSPACE", "0")
    if value not in ("0", "1") or (value == "1" and not catalog):
        raise RuntimeError("DBFOX_PI_WORKSPACE requires DBFOX_PI_CHAT=catalog")
    return value == "1"


def selected(session_factory: Callable[[], Session]) -> str | None:
    mode = os.environ.get("DBFOX_PI_CHAT", "0")
    if mode not in ("0", "1", "catalog"):
        raise RuntimeError("Unknown Pi chat selection")
    use_pi = mode != "0"
    workspace = workspace_profile(catalog=mode == "catalog")
    if use_pi and (getattr(sys, "frozen", False) or not os.environ.get("DBFOX_RUNTIME_DIR")):
        raise RuntimeError("Pi chat requires a separate development runtime")
    # Never pick up a queued/interrupted Run under a different model owner.
    # Fail before starting coordinator workers; release only in its original mode.
    with session_factory() as db:
        pending = select(AgentRun.request_json).where(
            AgentRun.status.not_in([status.value for status in TERMINAL_RUN_STATUSES])
        )
        for payload in db.scalars(pending):
            request = load_object(str(payload))
            if ((request.get("execution_engine") == ENGINE_ID) != use_pi
                    or (use_pi and request.get("execution_catalog", False) is not (mode == "catalog"))
                    or (use_pi and request.get("execution_workspace", False) is not workspace)):
                raise RuntimeError("Pending Runs require their original chat runtime")
    return mode if use_pi else None


def stamp(
    request: dict[str, object], refs: Sequence[ResourceScopeRef], mode: DeliveryMode,
    *, has_references: bool, project_id: str, catalog: bool,
) -> None:
    if (
        len(refs) != 1 or refs[0].kind != DATABASE or not project_id
        or mode not in {DeliveryMode.QUEUE, DeliveryMode.CANCEL_AND_REPLACE}
        or has_references or not request.get("model_digest")
    ):
        raise ValueError("Pi candidate requires one admitted database and a managed local model")
    request["execution_engine"] = ENGINE_ID
    request["execution_project"] = project_id
    if catalog:
        request["execution_catalog"] = True
    if workspace_profile(catalog=catalog):
        request["execution_workspace"] = True
