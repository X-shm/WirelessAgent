"""First-party, daily counters. Keep traffic statistics separate from Q&A content."""

import asyncio
import hashlib
import hmac
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Literal

from sqlalchemy import Date, DateTime, Integer, String, delete, distinct, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.config import settings
from app.models.base import Base, utcnow
from app.models.user import User
from app.services.monitoring import notify_dashboard


class DailyUsage(Base):
    __tablename__ = "daily_usage"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    kind: Mapped[str] = mapped_column(String(10), primary_key=True)
    actor: Mapped[str] = mapped_column(String(64), primary_key=True)
    hits: Mapped[int] = mapped_column(Integer, nullable=False)


class Presence(Base):
    __tablename__ = "site_presence"

    browser: Mapped[str] = mapped_column(String(64), primary_key=True)
    account: Mapped[str | None] = mapped_column(String(64), nullable=True)
    seen: Mapped[datetime] = mapped_column(DateTime, index=True)


ONLINE_SECONDS = 90


def digest(namespace: str, identifier: str) -> str:
    return hmac.new(
        settings.secret_key.encode(), f"usage:{namespace}:{identifier}".encode(), hashlib.sha256
    ).hexdigest()


async def heartbeat(db: AsyncSession, browser_id: str, user: User):
    now = utcnow()
    account = None if user.email.endswith("@anonymous.local") else digest("account", user.id)
    insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    stmt = insert(Presence).values(browser=digest("browser", browser_id), account=account, seen=now)
    await db.execute(stmt.on_conflict_do_update(
        index_elements=["browser"], set_={"seen": now, "account": account},
        where=Presence.seen <= now
    ))
    await db.execute(delete(Presence).where(Presence.seen < now - timedelta(minutes=10)))
    await db.commit()
    notify_dashboard()


async def online(db: AsyncSession):
    recent = Presence.seen >= utcnow() - timedelta(seconds=ONLINE_SECONDS)
    guests, accounts = (await db.execute(select(
        func.count(Presence.browser) - func.count(Presence.account),
        func.count(distinct(Presence.account)),
    ).where(recent))).one()
    return {"guests": guests, "accounts": accounts, "total": guests + accounts,
            "window_seconds": ONLINE_SECONDS}


def today() -> date:
    return datetime.now(timezone(timedelta(hours=8))).date()


def is_admin(user: User | None) -> bool:
    allowed = {uid.strip() for uid in settings.analytics_admin_ids.split(",") if uid.strip()}
    return bool(user and user.id in allowed and not user.email.endswith("@anonymous.local"))


async def record(db: AsyncSession, kind: Literal["visit", "login", "register", "chat", "work", "uploads"], identifier: str):
    """Only call after business writes commit. Telemetry failures must not break login."""
    actor = digest("browser" if kind == "visit" else "account", identifier) if identifier else "all"
    try:
        insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
        stmt = insert(DailyUsage).values(day=today(), kind=kind, actor=actor, hits=1)
        stmt = stmt.on_conflict_do_update(
            index_elements=["day", "kind", "actor"], set_={"hits": DailyUsage.hits + 1}
        )
        await asyncio.wait_for(db.execute(stmt), timeout=2)
        await db.commit()
        notify_dashboard()
        return True
    except Exception as exc:
        await db.rollback()
        logging.getLogger(__name__).warning("Usage counter unavailable (%s)", type(exc).__name__)
        return False


async def record_activity(kind: Literal["chat", "work", "uploads"]):
    # Never roll back a successful send or upload if the metrics database fails.
    from app.database import async_session
    try:
        async with async_session() as db:
            await record(db, kind, "")
    except Exception as exc:
        logging.getLogger(__name__).warning("Activity counter unavailable (%s)", type(exc).__name__)


async def summary(db: AsyncSession, days: int):
    end = today()
    start = end - timedelta(days=days - 1)
    counters = {"views": 0, "visitors": 0, "logins": 0, "accounts": 0, "registrations": 0}
    counters.update(chat=0, work=0, uploads=0)
    daily = {
        start + timedelta(days=i): dict(counters) for i in range(days)
    }
    totals = dict(counters)
    table = DailyUsage
    window = table.day.between(start, end)

    def fill(row, kind, hits, unique):
        if kind == "visit":
            row.update(views=hits, visitors=unique)
        elif kind == "login":
            row.update(logins=hits, accounts=unique)
        elif kind == "register":
            row.update(registrations=unique)
        elif kind in {"chat", "work", "uploads"}:
            row[kind] = hits

    grouped = select(table.kind, func.sum(table.hits), func.count(distinct(table.actor)))
    for kind, hits, unique in await db.execute(grouped.where(window).group_by(table.kind)):
        fill(totals, kind, hits, unique)
    by_day = grouped.add_columns(table.day).where(window).group_by(table.day, table.kind)
    for kind, hits, unique, day in await db.execute(by_day):
        fill(daily[day], kind, hits, unique)
    first = await db.scalar(select(func.min(table.day)))
    lifetime = dict(counters)
    for kind, hits, unique in await db.execute(grouped.group_by(table.kind)):
        fill(lifetime, kind, hits, unique)
    registered = await db.scalar(
        select(func.count(User.id)).where(~User.email.endswith("@anonymous.local"))
    )
    return {
        "start": start, "end": end, "first_record": first, "totals": totals,
        "lifetime": lifetime, "registered": registered,
        "daily": [dict(day=day, **values) for day, values in daily.items()],
    }
