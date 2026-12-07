"""Durable repository for Agent Dock surfaces and active focus state."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from engine.agent.dock import (
    DOCK_RESOURCE_PREFIX, DockResourceTarget, DockStateProjection, DockSurfaceKind, DockSurfaceProjection,
)
from engine.agent.events import COMMIT_NOTIFICATIONS, RuntimeEventType
from engine.agent.repositories.events import EventRepository
from engine.agent.repositories.write_transaction import begin_agent_write
from engine.json_codec import JsonCodecError, dumps as json_dumps, loads as json_loads
from engine.models import AgentSession, SessionDockSurface, generate_uuid


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _load_state(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json_loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except JsonCodecError:
        return {}


def _to_projection(row: SessionDockSurface) -> DockSurfaceProjection:
    return DockSurfaceProjection(
        surface_key=str(row.surface_key),
        kind=str(row.kind),  # type: ignore[arg-type]
        title=str(row.title),
        target_id=str(row.target_id) if row.target_id else None,
        target_url=str(row.target_url) if row.target_url else None,
        resource_target=DockResourceTarget.model_validate_json(str(row.resource_target_json)) if row.resource_target_json else None,
        state=_load_state(str(row.state_json) if row.state_json else None),
        is_pinned=bool(row.is_pinned),
        is_preview=bool(row.is_preview),
        order_index=int(row.order_index or 0),
        version=int(row.version or 1),
    )


class DockSurfaceRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def _lock_session(self, session_id: str) -> AgentSession:
        begin_agent_write(self.session)
        aggregate = self.session.get(AgentSession, session_id, populate_existing=True)
        if aggregate is None or aggregate.deleted_at is not None:
            raise KeyError(f"Unknown Agent Session: {session_id}")
        return aggregate

    def get_state(self, session_id: str) -> DockStateProjection:
        aggregate = self.session.get(AgentSession, session_id)
        if aggregate is None or aggregate.deleted_at is not None:
            return DockStateProjection()
        rows = self.session.execute(
            select(SessionDockSurface)
            .where(SessionDockSurface.session_id == session_id)
            .order_by(SessionDockSurface.order_index.asc(), SessionDockSurface.created_at.asc())
        ).scalars().all()
        surfaces = [_to_projection(row) for row in rows]
        active_key = str(aggregate.active_dock_surface_key) if aggregate.active_dock_surface_key else None
        if active_key and not any(s.surface_key == active_key for s in surfaces):
            active_key = surfaces[-1].surface_key if surfaces else None
        return DockStateProjection(active_surface_key=active_key, surfaces=surfaces, cursor=int(aggregate.event_sequence or 0))

    def present_surface(
        self,
        session_id: str,
        *,
        surface_key: str,
        kind: DockSurfaceKind,
        title: str,
        target_id: str | None = None,
        target_url: str | None = None,
        resource_target: DockResourceTarget | None = None,
        state: dict[str, Any] | None = None,
        preview: bool = False,
        focus: bool = True,
        protect_pinned_focus: bool = True,
        run_id: str | None = None,
        turn_id: str | None = None,
    ) -> tuple[DockStateProjection, bool]:
        """Persist or update a Dock surface and emit a durable dock.updated event.

        Returns ``(state, focused)`` where ``focused`` is False when an existing
        pinned surface retained user focus.
        """
        is_resource = kind == "resource"
        if is_resource != (resource_target is not None) or is_resource != surface_key.startswith(DOCK_RESOURCE_PREFIX):
            raise KeyError("Resource surfaces require an authorized resource target and resource surface key")
        aggregate = self._lock_session(session_id)
        now = _utcnow()
        rows = list(self.session.execute(
            select(SessionDockSurface)
            .where(SessionDockSurface.session_id == session_id)
            .order_by(SessionDockSurface.order_index.asc(), SessionDockSurface.created_at.asc())
        ).scalars().all())

        existing = next((r for r in rows if r.surface_key == surface_key), None)
        if existing is not None:
            existing.title = title[:500]
            existing.kind = kind
            if target_id is not None:
                existing.target_id = target_id
            if target_url is not None:
                existing.target_url = target_url
            if state is not None:
                merged = _load_state(str(existing.state_json) if existing.state_json else None)
                merged.update(state)
                existing.state_json = json_dumps(merged)
            if not preview and existing.is_preview:
                existing.is_preview = False
            existing.version = int(existing.version or 1) + 1
            existing.updated_at = now
        else:
            # Preview slot reuse: replace an existing unpinned preview of the same kind.
            replaced_preview = (
                next((r for r in rows if r.is_preview and not r.is_pinned and r.kind == kind), None)
                if preview
                else None
            )
            if replaced_preview is not None:
                order_index = int(replaced_preview.order_index or 0)
                self.session.delete(replaced_preview)
                self.session.flush()
            else:
                order_index = max((int(r.order_index or 0) for r in rows), default=-1) + 1
            self.session.add(
                SessionDockSurface(
                    id=generate_uuid(),
                    session_id=session_id,
                    surface_key=surface_key,
                    kind=kind,
                    title=title[:500],
                    target_id=target_id,
                    target_url=target_url,
                    resource_target_json=resource_target.model_dump_json() if resource_target else None,
                    state_json=json_dumps(state or {}),
                    is_pinned=False,
                    is_preview=preview,
                    order_index=order_index,
                    version=1,
                    created_at=now,
                    updated_at=now,
                )
            )

        focused = False
        if focus:
            active_key = str(aggregate.active_dock_surface_key) if aggregate.active_dock_surface_key else None
            active_row = next((r for r in rows if r.surface_key == active_key), None) if active_key else None
            if protect_pinned_focus and active_row is not None and active_row.is_pinned and active_row.surface_key != surface_key:
                focused = False
            else:
                aggregate.active_dock_surface_key = surface_key
                focused = True
        aggregate.updated_at = now
        self.session.flush()
        projection = self.get_state(session_id)
        self._emit_dock_updated(aggregate, projection, run_id=run_id, turn_id=turn_id, now=now)
        return projection, focused

    def focus_surface(
        self,
        session_id: str,
        surface_key: str,
        *,
        run_id: str | None = None,
        turn_id: str | None = None,
    ) -> DockStateProjection:
        aggregate = self._lock_session(session_id)
        target = self.session.execute(
            select(SessionDockSurface).where(
                SessionDockSurface.session_id == session_id,
                SessionDockSurface.surface_key == surface_key,
            )
        ).scalar_one_or_none()
        if target is None:
            raise KeyError(f"Unknown Dock surface: {surface_key}")
        now = _utcnow()
        aggregate.active_dock_surface_key = surface_key
        aggregate.updated_at = now
        self.session.flush()
        projection = self.get_state(session_id)
        self._emit_dock_updated(aggregate, projection, run_id=run_id, turn_id=turn_id, now=now)
        return projection

    def close_surface(
        self,
        session_id: str,
        surface_key: str,
        *,
        run_id: str | None = None,
        turn_id: str | None = None,
    ) -> DockStateProjection:
        aggregate = self._lock_session(session_id)
        target = self.session.execute(
            select(SessionDockSurface).where(
                SessionDockSurface.session_id == session_id,
                SessionDockSurface.surface_key == surface_key,
            )
        ).scalar_one_or_none()
        if target is None:
            return self.get_state(session_id)
        now = _utcnow()
        self.session.delete(target)
        self.session.flush()
        if aggregate.active_dock_surface_key == surface_key:
            remaining = self.session.execute(
                select(SessionDockSurface)
                .where(SessionDockSurface.session_id == session_id)
                .order_by(SessionDockSurface.order_index.asc(), SessionDockSurface.created_at.asc())
            ).scalars().all()
            aggregate.active_dock_surface_key = str(remaining[-1].surface_key) if remaining else None
        aggregate.updated_at = now
        self.session.flush()
        projection = self.get_state(session_id)
        self._emit_dock_updated(aggregate, projection, run_id=run_id, turn_id=turn_id, now=now)
        return projection

    def set_pinned(
        self,
        session_id: str,
        surface_key: str,
        pinned: bool,
    ) -> DockStateProjection:
        aggregate = self._lock_session(session_id)
        target = self.session.execute(
            select(SessionDockSurface).where(
                SessionDockSurface.session_id == session_id,
                SessionDockSurface.surface_key == surface_key,
            )
        ).scalar_one_or_none()
        if target is None:
            raise KeyError(f"Unknown Dock surface: {surface_key}")
        now = _utcnow()
        target.is_pinned = pinned
        if pinned:
            target.is_preview = False
        target.version = int(target.version or 1) + 1
        target.updated_at = now
        aggregate.updated_at = now
        self.session.flush()
        projection = self.get_state(session_id)
        self._emit_dock_updated(aggregate, projection, run_id=None, turn_id=None, now=now)
        return projection

    def update_state(
        self,
        session_id: str,
        surface_key: str,
        state: dict[str, Any],
    ) -> DockStateProjection:
        aggregate = self._lock_session(session_id)
        target = self.session.execute(
            select(SessionDockSurface).where(
                SessionDockSurface.session_id == session_id,
                SessionDockSurface.surface_key == surface_key,
            )
        ).scalar_one_or_none()
        if target is None:
            raise KeyError(f"Unknown Dock surface: {surface_key}")
        now = _utcnow()
        merged = _load_state(str(target.state_json) if target.state_json else None)
        merged.update(state)
        target.state_json = json_dumps(merged)
        target.is_preview = False
        target.version = int(target.version or 1) + 1
        target.updated_at = now
        aggregate.updated_at = now
        self.session.flush()
        projection = self.get_state(session_id)
        self._emit_dock_updated(aggregate, projection, run_id=None, turn_id=None, now=now)
        return projection

    def _emit_dock_updated(
        self,
        aggregate: AgentSession,
        projection: DockStateProjection,
        *,
        run_id: str | None,
        turn_id: str | None,
        now: datetime,
    ) -> None:
        projection.cursor = int(aggregate.event_sequence or 0) + 1
        EventRepository(self.session).append_locked(
            aggregate,
            RuntimeEventType.DOCK_UPDATED,
            run_id=run_id,
            turn_id=turn_id,
            payload={"dock": projection.model_dump(mode="json")},
            now=now,
        )
        self.session.flush()

    @staticmethod
    def notify_committed(session_id: str) -> None:
        COMMIT_NOTIFICATIONS.publish(session_id)
