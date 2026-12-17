"""Private site metrics and per-account question exports."""
import asyncio
import csv
import io
from datetime import datetime, timedelta, timezone

from jose import jwt
from app.config import settings
from app.routes.auth import LoginRequest, verify_password
from app.services.monitoring import monitor
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, UUID4
from app.models.user import User
from app.models.session import Session
from app.limiter import limiter
from app.services.site_usage import heartbeat, is_admin, online, record, summary
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from app.database import get_db
from app.models.analytics import Analytics

router = APIRouter(prefix="/api/analytics", tags=["analytics"])


class Visit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    visitor_id: UUID4


async def require_admin(request: Request, db: AsyncSession = Depends(get_db)):
    user = await db.get(User, request.state.user_id)
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="仅限统计管理员")
    return user


@router.post("/login")
@limiter.limit("5/minute")
async def admin_login(request: Request, response: Response, credentials: LoginRequest,
                      db: AsyncSession = Depends(get_db)):
    user = await db.scalar(select(User).where(User.email == credentials.email))
    if (
        not user or len(credentials.password.encode()) > 72
        or not await asyncio.to_thread(verify_password, credentials.password, user.password_hash)
        or not is_admin(user)
    ):
        raise HTTPException(status_code=403, detail="账号、密码或管理员权限不正确")
    payload = {"sub": user.id, "scope": "monitor",
               "exp": datetime.now(timezone.utc) + timedelta(hours=1)}
    response.headers["Cache-Control"] = "no-store"
    return {"access_token": jwt.encode(payload, settings.secret_key, algorithm=settings.jwt_algorithm)}


@router.post("/heartbeat", status_code=204)
@limiter.limit("120/minute")
async def presence(request: Request, body: Visit, db: AsyncSession = Depends(get_db)):
    user = await db.get(User, request.state.user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="用户不存在")
    await heartbeat(db, str(body.visitor_id), user)
    return Response(status_code=204)


@router.get("/monitor")
async def dashboard(response: Response, days: int = Query(7, ge=1, le=90),
                    user: User = Depends(require_admin), db: AsyncSession = Depends(get_db)):
    response.headers["Cache-Control"] = "private, no-store"
    return {
        "admin": user.display_name,
        "presence": await online(db),
        "usage": await summary(db, days),
        "system": monitor.report(),
    }


@router.post("/visit", status_code=204)
@limiter.limit("120/minute")
async def visit(request: Request, body: Visit, db: AsyncSession = Depends(get_db)):
    if not await record(db, "visit", str(body.visitor_id)):
        raise HTTPException(status_code=503, detail="统计服务暂不可用")
    return Response(status_code=204)


@router.get("/summary", dependencies=[Depends(require_admin)])
async def usage(response: Response, days: int = Query(7, ge=1, le=90), db: AsyncSession = Depends(get_db)):
    response.headers["Cache-Control"] = "private, no-store"
    return await summary(db, days)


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
