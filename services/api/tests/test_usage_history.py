import asyncio
from datetime import date, datetime
import json

from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.models.base import Base
from app.models.file import File
from app.models.library_file import LibraryFile
from app.models.message import Message, MessageRole
from app.models.session import Session
from app.models.user import User
from app.services.site_usage import DailyUsage
from app.services.usage_history import history_report


def test_history_before_and_after_traffic_tracking():
    async def exercise():
        engine = create_async_engine("sqlite+aiosqlite://")
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with AsyncSession(engine) as db:
            empty = await history_report(db)
            assert empty["daily"] == [] and empty["start"] is None
            first = datetime(2026, 7, 1, 15, 59, 59, 999999)
            second = datetime(2026, 7, 1, 16)
            for name, domain in (("private-user", "example.org"), ("visitor", "anonymous.local")):
                db.add(User(id=name, display_name=name, email=f"{name}@{domain}",
                            password_hash="hidden", created_at=first))
                db.add(Session(id=name, title="private title", user_id=name, created_at=first))
                for stamp in (first, second):
                    for role in (MessageRole.user, MessageRole.assistant):
                        db.add(Message(session_id=name, role=role, content="private content", created_at=stamp))
            for model, stamp in ((File, first), (LibraryFile, second)):
                db.add(model(user_id="private-user", filename="private.txt", storage_path="/private", created_at=stamp))
            await db.commit()
            before = await history_report(db)
            assert before["totals"] == dict(registrations=1, guest_accounts=1, sessions=2, senders=1,
                                             guest_senders=1, messages=4, uploads=1, visitors=None,
                                             views=None, accounts=None, logins=None)
            assert [row["messages"] for row in before["daily"]] == [2, 2]
            assert [row["uploads"] for row in before["daily"]] == [1, 0]
            for day in (date(2026, 12, 16), date(2026, 12, 17)):
                db.add(DailyUsage(day=day, kind="visit", actor="private-browser", hits=4))
                db.add(DailyUsage(day=day, kind="login", actor="private-user", hits=2))
                db.add(DailyUsage(day=day, kind="chat", actor="all", hits=5))
            await db.commit()
            report = await history_report(db)
            assert report == await history_report(db)
            assert report["traffic_start"] == "2026-12-16" and len(report["daily"]) > 90
            assert report["daily"][0].get("visitors") is None
            assert report["totals"] == dict(before["totals"], visitors=1, views=8, accounts=1, logins=4)
            assert "private" not in json.dumps(report)
        await engine.dispose()

    asyncio.run(exercise())
