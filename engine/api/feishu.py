"""Desktop-only Feishu grants. No inbound webhook or credential fields."""

from hashlib import sha256

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from engine import continuing, feishu, feishu_cli as cli
from engine.json_codec import canonical_dumps, load_object
from engine.models import AgentRun, AgentSession, FeishuExchange, FeishuLink, Project

router = APIRouter(prefix="/feishu")


class OfficeProfile(BaseModel):
    profile: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    session: str


class OfficePreview(OfficeProfile):
    app: str
    peer: str
    model: str
    resources: list[list[str]]
    fingerprint: str


class OfficeGrant(OfficeProfile):
    fingerprint: str
    incoming: bool
    replies: bool
    document: str = Field(pattern=r"^[a-zA-Z0-9_-]{0,128}$")
    tasks: dict[str, int]


class OfficeStatus(OfficeProfile):
    id: str
    app: str
    peer: str
    project: str
    title: str
    incoming: bool
    replies: bool
    document: str
    tasks: list[str]
    listening: bool
    comments: bool
    issue: bool
    uncertain: bool
    last_run: str | None
    last_delivery: str | None


def preview(db, snapshot, body, app, peer):
    origin = db.scalar(
        select(AgentRun)
        .where(
            AgentRun.session_id == body.session,
            AgentRun.status == "completed",
        )
        .order_by(AgentRun.session_sequence.desc())
        .limit(1)
    )
    if not origin:
        raise ValueError()
    scope = continuing.permissions(db, origin, snapshot)
    key = canonical_dumps([origin.id, scope, app, peer, body.profile])
    return OfficePreview(
        profile=body.profile,
        session=body.session,
        app=app,
        peer=peer,
        model=origin.model_name or "",
        resources=scope["resources"],
        fingerprint=sha256(key.encode()).hexdigest(),
    )


@router.post("/preview", operation_id="feishu_preview")
def inspect(body: OfficeProfile, request: Request) -> OfficePreview:
    office = request.app.state.office
    try:
        app, peer = cli.verified_identity(body.profile)
        with office.factory() as db:
            return preview(db, office.snapshot, body, app, peer)
    except cli.Unavailable as exc:
        raise HTTPException(409, str(exc)) from None
    except ValueError:
        raise HTTPException(409, "请先在当前项目完成一次对话。") from None


@router.post("/links", operation_id="feishu_bind")
def connect(body: OfficeGrant, request: Request) -> bool:
    office = request.app.state.office
    try:
        app, peer = cli.verified_identity(body.profile, bool(body.incoming or body.tasks))
        with office.factory.begin() as db:
            from engine.agent.repositories.write_transaction import begin_agent_write
            from engine.models import ContinuingTask

            begin_agent_write(db)
            if preview(db, office.snapshot, body, app, peer).fingerprint != body.fingerprint:
                raise ValueError()
            for key, version in body.tasks.items():
                task = db.get(ContinuingTask, key)
                if not task or task.revision != version:
                    raise ValueError()
            feishu.bind(
                db,
                office.snapshot,
                body.session,
                body.profile,
                app,
                peer,
                body.incoming,
                body.replies,
                body.document,
                body.tasks,
            )
        return True
    except (ValueError, IntegrityError, cli.Unavailable):
        raise HTTPException(409, "应用已绑定、身份不可用或授权范围有变化，请重新核对。") from None


@router.get("/links", operation_id="feishu_links")
def links(request: Request) -> list[OfficeStatus]:
    office = request.app.state.office
    with office.factory() as db:
        result = []
        for link, session in db.execute(
            select(FeishuLink, AgentSession).join(AgentSession, AgentSession.id == FeishuLink.session_id)
        ):
            cfg = feishu.settings(link)
            project = load_object(link.scope)["project"]
            recent = (
                select(FeishuExchange)
                .where(FeishuExchange.link_id == link.id)
                .order_by(FeishuExchange.created.desc())
            )
            latest = db.scalar(
                recent.where(
                    FeishuExchange.key.like("im.%") | FeishuExchange.key.like("drive.%"),
                    FeishuExchange.run_id.is_not(None),
                ).limit(1)
            )
            sent = db.scalar(
                recent.where(FeishuExchange.state.in_(("sent", "pending", "uncertain"))).limit(1)
            )
            issue = any(owner == link.id for owner, _ in office.errors.copy())
            try:
                feishu.checked(db, link, office.snapshot)
            except ValueError:
                issue = True
            result.append(
                OfficeStatus(
                    **{**cfg, "tasks": list(cfg["tasks"])},
                    project=project,
                    title=f"{db.get(Project, project).name} · {session.title or '对话'}",
                    listening=(link.id, cli.MESSAGE) in office.ready,
                    comments=(link.id, cli.COMMENT) in office.ready,
                    issue=issue,
                    uncertain=db.scalar(recent.where(FeishuExchange.state == "uncertain").limit(1))
                    is not None,
                    last_run=latest.run_id if latest else None,
                    last_delivery=sent.state if sent else None,
                )
            )
        return result


@router.delete("/links/{link_id}", operation_id="feishu_disconnect")
def disconnect(link_id: str, request: Request) -> bool:
    office = request.app.state.office
    try:
        with office.factory.begin() as db:
            session = feishu.revoke(db, link_id)
    except ValueError:
        raise HTTPException(409, "连接已变化。") from None
    office.disconnect(link_id)
    office.coordinator.wake(session)
    return True
