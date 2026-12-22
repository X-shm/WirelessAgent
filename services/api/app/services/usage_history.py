"""Aggregate retained records separately from the event counters in site_usage."""

from datetime import date, timedelta

from sqlalchemy import distinct, func, inspect, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.file import File
from app.models.library_file import LibraryFile
from app.models.message import Message, MessageRole
from app.models.session import Session
from app.models.user import User
from app.services.site_usage import DailyUsage


def _beijing_day(column, dialect):
    if dialect == "postgresql":
        return func.to_char(column + timedelta(hours=8), "YYYY-MM-DD")
    # SQLite date() rounds fractions of a millisecond across midnight.
    return func.date(func.substr(column, 1, 19), "+8 hours")


async def history_report(db: AsyncSession) -> dict:
    """Only read aggregates. No titles, message bodies or account identifiers leave SQL."""
    connection = await db.connection()
    tables = await connection.run_sync(lambda conn: set(inspect(conn).get_table_names()))
    dialect = connection.dialect.name
    rows = {}

    async def collect(statement):
        for row in (await db.execute(statement)).mappings():
            if row["day"]:
                rows.setdefault(row["day"], {}).update(row)

    guest = User.email.endswith("@anonymous.local")
    registered = _beijing_day(User.created_at, dialect)
    await collect(select(
        registered.label("day"),
        func.count().filter(~guest).label("registrations"),
        func.count().filter(guest).label("guest_accounts"),
    ).group_by(registered))

    created = _beijing_day(Session.created_at, dialect)
    await collect(select(created.label("day"), func.count().label("sessions")).group_by(created))

    sent = _beijing_day(Message.created_at, dialect)
    senders = select(
        func.count(distinct(User.id)).filter(~guest).label("senders"),
        func.count(distinct(User.id)).filter(guest).label("guest_senders"),
        func.count().label("messages"),
    ).select_from(Message).join(Session, Message.session_id == Session.id).join(
        User, Session.user_id == User.id
    ).where(Message.role == MessageRole.user, Message.created_at.is_not(None))
    await collect(senders.add_columns(sent.label("day")).group_by(sent))
    totals = dict((await db.execute(senders)).mappings().one())
    measures = ["registrations", "guest_accounts", "sessions", "messages", "senders", "guest_senders"]

    # A file saved from chat into the library keeps its original storage path.
    files = [
        select(model.storage_path, model.created_at)
        for model in (File, LibraryFile) if model.__tablename__ in tables
    ]
    if files:
        sources = union_all(*files).subquery()
        uploads = select(func.min(sources.c.created_at).label("created_at")).group_by(
            sources.c.storage_path
        ).subquery()
        uploaded = _beijing_day(uploads.c.created_at, dialect)
        await collect(select(uploaded.label("day"), func.count().label("uploads")).group_by(uploaded))
        measures.append("uploads")
    else:
        totals["uploads"] = None

    traffic = ("visitors", "views", "accounts", "logins")
    totals.update(dict.fromkeys(traffic))
    traffic_start = None
    if DailyUsage.__tablename__ in tables:
        visit = DailyUsage.kind == "visit"
        login = DailyUsage.kind == "login"
        counters = select(
            func.count(distinct(DailyUsage.actor)).filter(visit).label("visitors"),
            func.coalesce(func.sum(DailyUsage.hits).filter(visit), 0).label("views"),
            func.count(distinct(DailyUsage.actor)).filter(login).label("accounts"),
            func.coalesce(func.sum(DailyUsage.hits).filter(login), 0).label("logins"),
        ).where(visit | login)
        traffic_days = await db.execute(counters.add_columns(DailyUsage.day).group_by(DailyUsage.day))
        for row in traffic_days.mappings():
            key = row["day"].isoformat()
            rows.setdefault(key, {"day": key}).update({metric: row[metric] for metric in traffic})
            if traffic_start is None or key < traffic_start:
                traffic_start = key
        if traffic_start:
            totals.update((await db.execute(counters)).mappings().one())

    for metric in measures:
        if metric not in totals:
            totals[metric] = sum(row.get(metric, 0) for row in rows.values())
    daily = []
    if rows:
        first, last = date.fromisoformat(min(rows)), date.fromisoformat(max(rows))
        for offset in range((last - first).days + 1):
            key = (first + timedelta(days=offset)).isoformat()
            values = dict.fromkeys(measures, 0) if key in rows else {}
            daily.append({"day": key, **values, **rows.get(key, {})})
    return {
        "source": "database", "traffic_start": traffic_start,
        "start": min(rows, default=None), "end": max(rows, default=None),
        "totals": totals, "daily": daily,
    }
