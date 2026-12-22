"""Private site metrics and per-account question exports."""
import asyncio
import csv
import json
import secrets
from contextlib import aclosing
from time import time
from fastapi.encoders import jsonable_encoder
import io
from datetime import datetime, timedelta, timezone

from jose import jwt
from app.config import settings
from typing import Annotated, Literal
from app.routes.auth import hash_password, verify_password
from app.services.monitoring import dashboard_ticks, monitor, notify_dashboard
from app.services.model_status import model_report
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, EmailStr, SecretStr, StringConstraints, UUID4
from sqlalchemy.exc import IntegrityError
from app.models.base import new_uuid, utcnow
from app.models.monitor_viewer import MonitorViewer
from app.models.user import User
from app.models.session import Session
from app.limiter import limiter
from app.services.site_usage import heartbeat, is_admin, online, record, summary
from app.services.usage_history import history_report
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update
from app.database import async_session, get_db
from app.models.analytics import Analytics

router = APIRouter(prefix="/api/analytics", tags=["analytics"])


class Visit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    visitor_id: UUID4


Number = Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]{13}$")]


class MonitorLogin(BaseModel):
    email: EmailStr | Number
    password: SecretStr
    new_password: SecretStr | None = None


class ViewerChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: Number
    action: Literal["enable", "disable", "reissue"]


def public_viewer(viewer: MonitorViewer):
    return {"username": viewer.username, "enabled": viewer.enabled,
            "pending": viewer.activate_by is not None,
            "expired": bool(viewer.activate_by and viewer.activate_by <= utcnow())}


def new_number():
    return str(10**13 + secrets.randbelow(9 * 10**13))


async def issue_number(db, *, manager=False):
    number = new_number()
    account = MonitorViewer(username=number, manager=manager, activate_by=utcnow() + timedelta(days=1),
                            password_hash=await asyncio.to_thread(hash_password, number))
    db.add(account)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "账号冲突，请重新创建") from None
    return account


async def require_reader(request: Request, db: AsyncSession = Depends(get_db)):
    scope = request.state.monitor_scope
    if scope in {"monitor_viewer", "monitor_manager"}:
        account = await db.get(MonitorViewer, request.state.user_id)
        if (not account or not account.enabled or account.activate_by is not None
                or account.revision != request.state.monitor_revision):
            raise HTTPException(401, "账号已失效，请重新登录")
        return {"admin": account.username, "role": "admin" if account.manager else "viewer"}
    user = await db.get(User, request.state.user_id)
    if not is_admin(user):
        raise HTTPException(403, "无监控权限")
    return {"admin": user.display_name, "role": "viewer" if scope == "monitor" else "admin"}


async def require_admin(reader: dict = Depends(require_reader)):
    if reader["role"] != "admin":
        raise HTTPException(403, "仅限统计管理员")


@router.get("/viewers", dependencies=[Depends(require_admin)])
async def list_viewers(response: Response, db: AsyncSession = Depends(get_db)):
    response.headers["Cache-Control"] = "private, no-store"
    rows = await db.scalars(select(MonitorViewer).where(MonitorViewer.manager.is_(False))
                            .order_by(MonitorViewer.created_at.desc()))
    return [public_viewer(viewer) for viewer in rows]


@router.post("/viewers", status_code=201, dependencies=[Depends(require_admin)])
async def create_viewer(response: Response, db: AsyncSession = Depends(get_db)):
    response.headers["Cache-Control"] = "private, no-store"
    return public_viewer(await issue_number(db))


@router.patch("/viewers", dependencies=[Depends(require_admin)])
async def update_viewer(body: ViewerChange, response: Response, db: AsyncSession = Depends(get_db)):
    response.headers["Cache-Control"] = "private, no-store"
    account = await db.scalar(select(MonitorViewer).where(
        MonitorViewer.username == body.username, MonitorViewer.manager.is_(False)))
    if not account:
        raise HTTPException(404, "账号不存在")
    changes = {"revision": new_uuid(), "enabled": body.action != "disable"}
    if body.action == "reissue":
        number = new_number()
        changes.update(username=number, activate_by=utcnow() + timedelta(days=1),
                       password_hash=await asyncio.to_thread(hash_password, number))
    result = await db.execute(update(MonitorViewer).where(
        MonitorViewer.id == account.id, MonitorViewer.revision == account.revision
    ).values(**changes).execution_options(synchronize_session=False))
    if result.rowcount != 1:
        raise HTTPException(409, "账号已发生变化，请刷新后重试")
    await db.commit()
    await db.refresh(account)
    notify_dashboard()
    return public_viewer(account)


@router.post("/login")
@limiter.limit("10/minute")
async def admin_login(request: Request, response: Response, credentials: MonitorLogin,
                      db: AsyncSession = Depends(get_db)):
    password = credentials.password.get_secret_value()
    denied = HTTPException(403, "账号、密码或监控权限不正确")
    response.headers["Cache-Control"] = "no-store"
    if len(password.encode()) > 72:
        raise denied
    if "@" in credentials.email:
        user = await db.scalar(select(User).where(User.email == credentials.email))
        if not is_admin(user) or not await asyncio.to_thread(verify_password, password, user.password_hash):
            raise denied
        payload = {"sub": user.id, "scope": "monitor_admin"}
    else:
        user = await db.scalar(select(MonitorViewer).where(MonitorViewer.username == credentials.email))
        if (not user or not user.enabled or (user.activate_by and user.activate_by <= utcnow())
                or not await asyncio.to_thread(verify_password, password, user.password_hash)):
            raise denied
        revision = user.revision
        if user.activate_by:
            if credentials.new_password is None:
                return {"change_required": True}
            changed = credentials.new_password.get_secret_value()
            if len(changed.strip()) < 12 or len(changed.encode()) > 72 or changed.strip() == user.username:
                raise HTTPException(422, "新密码须不同于账号，至少 12 个字符，最多 72 个 UTF-8 字节")
            revision = new_uuid()
            hashed = await asyncio.to_thread(hash_password, changed)
            result = await db.execute(update(MonitorViewer).where(
                MonitorViewer.id == user.id, MonitorViewer.revision == user.revision,
                MonitorViewer.enabled.is_(True), MonitorViewer.activate_by > utcnow()
            ).values(activate_by=None, password_hash=hashed, revision=revision)
                .execution_options(synchronize_session=False))
            if result.rowcount != 1:
                raise denied
            await db.commit()
        payload = {"sub": user.id, "scope": "monitor_manager" if user.manager else "monitor_viewer",
                   "revision": revision}
    payload["exp"] = datetime.now(timezone.utc) + timedelta(hours=1)
    return {"access_token": jwt.encode(payload, settings.secret_key, algorithm=settings.jwt_algorithm)}


@router.post("/heartbeat", status_code=204)
@limiter.limit("120/minute")
async def presence(request: Request, body: Visit, db: AsyncSession = Depends(get_db)):
    user = await db.get(User, request.state.user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="用户不存在")
    await heartbeat(db, str(body.visitor_id), user)
    return Response(status_code=204)


async def dashboard_data(days: int = Query(7, ge=1, le=90), db: AsyncSession = Depends(get_db)):
    return {
        "models": await model_report(),
        "presence": await online(db),
        "usage": await summary(db, days),
        "system": monitor.report(),
    }


@router.get("/monitor")
async def dashboard(response: Response, reader: dict = Depends(require_reader),
                    report: dict = Depends(dashboard_data)):
    response.headers["Cache-Control"] = "private, no-store"
    return {**reader, **report}



async def live_events(request, days):
    expires = request.state.expires_at or 0
    async with aclosing(dashboard_ticks()) as ticks:
        async for _ in ticks:
            try:
                if time() >= expires:
                    raise HTTPException(401)
                async with async_session() as db:
                    reader = await require_reader(request, db)
                    payload = {**reader, **await dashboard_data(days, db)}
                if time() >= expires:
                    raise HTTPException(401)
            except HTTPException as exc:
                yield "data: " + json.dumps({"status": exc.status_code}) + "\n\n"
                return
            yield "data: " + json.dumps(jsonable_encoder(payload), ensure_ascii=False) + "\n\n"


@router.get("/monitor/live")
async def live_dashboard(request: Request, days: int = Query(7, ge=1, le=90)):
    async with async_session() as db:
        await require_reader(request, db)
    if dashboard_data in request.app.dependency_overrides:
        raise HTTPException(409, "离线预览只提供汇总和网站可用性检查")
    return StreamingResponse(live_events(request, days), media_type="text/event-stream",
                             headers={"Cache-Control": "private, no-store, no-transform", "X-Accel-Buffering": "no"})

@router.post("/visit", status_code=204)
@limiter.limit("120/minute")
async def visit(request: Request, body: Visit, db: AsyncSession = Depends(get_db)):
    if not await record(db, "visit", str(body.visitor_id)):
        raise HTTPException(status_code=503, detail="统计服务暂不可用")
    return Response(status_code=204)


@router.get("/summary", dependencies=[Depends(require_reader)])
async def usage(response: Response, days: int = Query(7, ge=1, le=90), db: AsyncSession = Depends(get_db)):
    response.headers["Cache-Control"] = "private, no-store"
    return await summary(db, days)


async def history_source(db: AsyncSession = Depends(get_db)):
    return await history_report(db)


@router.get("/history", dependencies=[Depends(require_reader)])
async def usage_history(response: Response, report: dict = Depends(history_source)):
    response.headers["Cache-Control"] = "private, no-store"
    return report


@router.get("/export", response_model=None)
async def export_csv(request: Request, db: AsyncSession = Depends(get_db)):
    """Keep personal CSV export separate from the aggregate usage dashboard."""
    query = select(Analytics).join(Session, Session.id == Analytics.session_id)
    query = query.where(Session.user_id == request.state.user_id)
    result = await db.execute(query.order_by(Analytics.timestamp.desc()))
    rows = result.scalars().all()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["id", "session_id", "user_id", "question", "answer", "timestamp"])
    for r in rows:
        writer.writerow([r.id, r.session_id, r.user_id, r.question, r.answer, r.timestamp.isoformat()])

    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=analytics_export.csv"}
    )
