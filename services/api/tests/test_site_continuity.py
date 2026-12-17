"""Site API regression tests. Use an isolated TEST_DATABASE_URL or conftest's temporary SQLite."""
import asyncio
from datetime import timedelta
from pathlib import Path
import sqlite3
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url

from app.config import settings
from app.main import app, _ensure_columns
from app.models.base import Base
from app.routes import chat
from app.services import site_usage
from app.services.deploy_backup import check_release


@pytest.fixture(autouse=True)
def local_only(monkeypatch):
    async def skip_warmup():
        return False
    monkeypatch.setattr("app.main.warm_protocol_retriever", skip_warmup)
    monkeypatch.setattr(chat.limiter, "enabled", False)
    monkeypatch.setattr(settings, "analytics_admin_ids", "")


def headers(data):
    return {"Authorization": "Bearer " + data["access_token"]}


def account():
    return {"email": f"{uuid4().hex}@example.org", "password": "Pass12345", "display_name": "Tester"}


def test_guest_history_survives_login_and_restart(monkeypatch):
    received = []

    async def stream(messages, **kwargs):
        received.append(messages)
        yield "测试回答"

    monkeypatch.setattr(chat.openclaw, "chat_stream", stream)
    credentials = account()
    with TestClient(app) as client:
        guest = client.post("/api/auth/guest").json()
        old = headers(guest)
        sid = client.post("/api/sessions/?mode=chat", headers=old).json()["id"]
        client.post("/api/sessions/?mode=work", headers=old)
        conversation = {"session_id": sid, "mode": "talk", "message": "之前的问题"}
        assert client.post("/api/chat/stream", headers=old, json=conversation).status_code == 200
        user = headers(client.post("/api/auth/register", json=credentials).json())
        claim = {"guest_token": guest["access_token"]}
        assert client.post("/api/auth/claim", headers=user, json=claim).json()["migrated"] == 2
        assert client.post("/api/auth/claim", headers=user, json=claim).json()["migrated"] == 0
        assert client.get(f"/api/sessions/{sid}/messages", headers=old).status_code == 404
        assert "之前的问题" not in client.get("/api/analytics/export", headers=old).text
        assert "之前的问题" in client.get("/api/analytics/export", headers=user).text
    with TestClient(app) as client:
        user = headers(client.post("/api/auth/login", json=credentials).json())
        rows = client.get("/api/sessions/", headers=user).json()
        assert sorted((row["mode"], row["message_count"]) for row in rows) == [("chat", 2), ("work", 0)]
        assert client.post("/api/chat/stream", headers=user, json=dict(conversation, message="继续")).status_code == 200
        assert [item["content"] for item in received[-1]] == ["之前的问题", "测试回答", "继续"]
        assert len(client.get(f"/api/sessions/{sid}/messages", headers=user).json()) == 4


def test_aggregate_usage_and_permissions(monkeypatch):
    with TestClient(app) as client:
        endpoint = "/api/analytics/summary?days=7"
        assert client.get(endpoint).status_code == 401
        guest = headers(client.post("/api/auth/guest").json())
        assert client.get(endpoint, headers=guest).status_code == 403
        credentials = account()
        first = site_usage.today()
        monkeypatch.setattr(site_usage, "today", lambda: first)
        data = client.post("/api/auth/register", json=credentials).json()
        admin = headers(data)
        assert client.get(endpoint, headers=admin).status_code == 403
        assert client.get("/api/analytics/export", headers=admin).status_code == 200
        monkeypatch.setattr(settings, "analytics_admin_ids", data["user_id"])
        assert client.get("/api/auth/me", headers=admin).json()["can_view_usage"]
        monkeypatch.setattr(site_usage, "today", lambda: first + timedelta(days=1))
        initial = client.get(endpoint, headers=admin).json()
        monkeypatch.setattr(site_usage, "today", lambda: first)
        assert initial["totals"]["registrations"] >= 1
        visitor = {"visitor_id": str(uuid4())}
        assert client.post("/api/analytics/visit", json=dict(visitor, kind="login")).status_code == 422
        for body in [visitor, visitor, {"visitor_id": str(uuid4())}]:
            assert client.post("/api/analytics/visit", json=body).status_code == 204
        assert client.post("/api/auth/login", json=dict(credentials, password="wrong")).status_code == 401
        assert client.post("/api/auth/login", json=credentials).status_code == 200
        monkeypatch.setattr(site_usage, "today", lambda: first + timedelta(days=1))
        assert client.post("/api/analytics/visit", json=visitor).status_code == 204
        assert client.post("/api/auth/login", json=credentials).status_code == 200
        response = client.get(endpoint, headers=admin)
        assert "no-store" in response.headers["cache-control"]
        report = response.json()
        for scope in ("totals", "lifetime"):
            delta = {key: value - initial[scope][key] for key, value in report[scope].items()}
            assert delta == dict(views=4, visitors=2, logins=2, accounts=1, registrations=0,
                                 chat=0, work=0, uploads=0)
        assert len(report["daily"]) == 7
        for i, expected in [(-2, 2), (-1, 1)]:
            assert report["daily"][i]["visitors"] - initial["daily"][i]["visitors"] == expected
        for value in (visitor["visitor_id"], credentials["email"], data["user_id"]):
            assert value not in response.text


def test_upgrade_and_snapshot(tmp_path: Path):
    source = tmp_path / "old.db"
    url = make_url("sqlite+aiosqlite:///" + source.as_posix())
    folder = tmp_path / "snapshot"
    with sqlite3.connect(source) as db:
        db.executescript("""
            CREATE TABLE users (id TEXT PRIMARY KEY);
            CREATE TABLE sessions (id TEXT PRIMARY KEY, user_id TEXT);
            CREATE TABLE messages (id TEXT PRIMARY KEY, session_id TEXT, content TEXT);
            INSERT INTO users VALUES ('a');
            INSERT INTO sessions VALUES ('one','a');
            INSERT INTO messages VALUES ('m','one','历史回复');
        """)
    asyncio.run(check_release("backup", url, folder))
    engine = create_engine(url.set(drivername="sqlite"))
    with engine.begin() as conn:
        Base.metadata.create_all(conn)
        _ensure_columns(conn)
        _ensure_columns(conn)
        assert conn.exec_driver_sql("SELECT content, tool_calls FROM messages").one() == ("历史回复", None)
    asyncio.run(check_release("verify", url, folder))
    with engine.begin() as conn:
        conn.exec_driver_sql("DELETE FROM messages")
    with pytest.raises(ValueError, match="messages count decreased"):
        asyncio.run(check_release("verify", url, folder))
    with sqlite3.connect(folder / "database.sqlite") as restored:
        assert restored.execute("SELECT content FROM messages").fetchone() == ("历史回复",)
    engine.dispose()
