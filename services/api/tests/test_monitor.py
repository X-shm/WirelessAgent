"""Admin permissions, anonymised heartbeats, real usage, health and alert transitions."""
from datetime import timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from app.config import settings
from app.database import async_session
from app.main import app
from app.models.base import utcnow
from app.routes import chat
from app.services.monitoring import Monitor
from app.services.site_usage import Presence, digest
from scripts import monitor_site


@pytest.fixture()
def site(monkeypatch, tmp_path):
    async def skip_warmup():
        return False
    monkeypatch.setattr("app.main.warm_protocol_retriever", skip_warmup)
    monkeypatch.setattr(chat.limiter, "enabled", False)
    monkeypatch.setattr(settings, "analytics_admin_ids", "")
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    with TestClient(app) as client:
        yield client


def auth(data):
    return {"Authorization": "Bearer " + data["access_token"]}


def credentials():
    return dict(email=f"{uuid4().hex}@example.org", password="Monitor123", display_name="Test")


def test_independent_login_and_revocation(site, monkeypatch):
    url = "/api/analytics/monitor"
    login = "/api/analytics/login"
    admin = credentials()
    normal = site.post("/api/auth/register", json=admin).json()
    assert site.get(url).status_code == 401
    assert site.get(url, headers=auth(normal)).status_code == 403
    assert site.post(login, json=admin).status_code == 403
    monkeypatch.setattr(settings, "analytics_admin_ids", normal["user_id"])
    assert site.post(login, json=dict(admin, password="wrong")).status_code == 403
    header = auth(site.post(login, json=admin).json())
    snapshot = site.get(url, headers=header)
    assert snapshot.status_code == 200
    assert "no-store" in snapshot.headers["cache-control"]
    assert "rules" in snapshot.json()["system"]
    assert all(set(point) == {"time", "requests", "errors", "latency_ms", "db_ms", "error_pct"}
               for point in snapshot.json()["system"]["samples"])
    assert {rule["code"] for rule in snapshot.json()["system"]["rules"]} == {
        "db", "db_slow", "api_errors", "api_slow"
    }
    assert site.get("/api/analytics/history").status_code == 401
    history = site.get("/api/analytics/history", headers=header)
    assert history.status_code == 200 and "no-store" in history.headers["cache-control"]
    assert admin["email"] not in history.text and normal["user_id"] not in history.text
    assert "password" not in snapshot.text and normal["user_id"] not in snapshot.text
    assert site.get("/api/sessions/", headers=header).status_code == 403
    assert site.get("/api/analytics/export", headers=header).status_code == 403
    monkeypatch.setattr(settings, "analytics_admin_ids", "")
    assert site.get(url, headers=header).status_code == 403
    assert site.get("/api/analytics/history", headers=header).status_code == 403


def test_presence_dedup_guest_claim_and_timeout(site, monkeypatch):
    data = site.post("/api/auth/register", json=credentials()).json()
    admin = auth(data)
    monkeypatch.setattr(settings, "analytics_admin_ids", data["user_id"])
    guest = auth(site.post("/api/auth/guest").json())
    beat = "/api/analytics/heartbeat"
    url = "/api/analytics/monitor"
    get = lambda: site.get(url, headers=admin).json()["presence"]
    first, second = (dict(visitor_id=str(uuid4())) for _ in range(2))
    base = get()
    assert site.post(beat, json=first).status_code == 401
    assert site.post(beat, json=dict(first, account="admin"), headers=guest).status_code == 422
    for _ in range(2):
        assert site.post(beat, json=first, headers=guest).status_code == 204
    assert get()["guests"] == base["guests"] + 1
    for browser in (first, second):
        assert site.post(beat, json=browser, headers=admin).status_code == 204
    presence = get()
    assert presence["accounts"] == base["accounts"] + 1
    assert presence["guests"] == base["guests"] and presence["total"] == base["total"] + 1
    assert first["visitor_id"] not in site.get(url, headers=admin).text

    async def expire():
        async with async_session() as db:
            await db.execute(update(Presence).where(Presence.account == digest("account", data["user_id"]))
                             .values(seen=utcnow() - timedelta(seconds=91)))
            await db.commit()
    site.portal.call(expire)
    assert get() == base


def test_viewer_can_only_read_monitor_and_can_be_revoked(site, monkeypatch):
    prefix = "/api/analytics"
    entry, viewers = prefix + "/login", prefix + "/viewers"
    credentials_admin = credentials()
    main_account = site.post("/api/auth/register", json=credentials_admin).json()
    assert site.get(viewers, headers=auth(main_account)).status_code == 403
    monkeypatch.setattr(settings, "analytics_admin_ids", main_account["user_id"])
    manager = auth(site.post(entry, json=credentials_admin).json())
    issued = site.post(viewers, headers=manager)
    assert issued.status_code == 201
    name = issued.json()["username"]
    assert len(name) == 14 and name.isdecimal() and issued.json()["pending"]
    second = site.post(viewers, headers=manager).json()["username"]
    assert second != name
    login = {"email": name, "password": name}
    assert site.post(entry, json=login).json() == {"change_required": True}
    assert site.post(entry, json=dict(login, new_password=name)).status_code == 422
    password = uuid4().hex
    activated = site.post(entry, json=dict(login, new_password=password))
    assert activated.status_code == 200
    viewer = auth(activated.json())
    assert site.post(entry, json=login).status_code == 403
    assert site.post(entry, json=dict(login, password=password)).status_code == 200
    assert site.get(prefix + "/monitor", headers=viewer).json()["role"] == "viewer"
    for path in ("/summary", "/history"):
        assert site.get(prefix + path, headers=viewer).status_code == 200
    for path in (viewers, prefix + "/export", "/api/sessions/", "/api/auth/me", "/api/projects/"):
        assert site.get(path, headers=viewer).status_code == 403
    assert site.post(viewers, headers=viewer).status_code == 403
    assert site.patch(viewers, headers=viewer, json={"username": name, "action": "enable"}).status_code == 403
    def change(action):
        return site.patch(viewers, headers=manager, json={"username":name, "action":action}).json()
    assert not change("disable")["enabled"]
    assert site.post(entry, json=dict(login, password=password)).status_code == 403
    assert change("enable")["enabled"]
    assert site.get(prefix + "/monitor", headers=viewer).status_code == 401
    refreshed = auth(site.post(entry, json=dict(login, password=password)).json())
    changed = change("reissue")
    assert changed["pending"] and changed["username"] != name
    assert site.get(prefix + "/history", headers=refreshed).status_code == 401
    assert site.post(entry, json=dict(login, password=password)).status_code == 403
    assert "password" not in site.get(viewers, headers=manager).text


def test_expired_numeric_credentials_and_manager(site):
    from app.routes.analytics import issue_number
    async def prepare():
        async with async_session() as db:
            admin = await issue_number(db, manager=True)
            expired = await issue_number(db)
            expired.activate_by = utcnow() - timedelta(seconds=1)
            await db.commit()
            return admin.username, expired.username
    name, expired = site.portal.call(prepare)
    assert site.post("/api/analytics/login", json={"email":expired,"password":expired}).status_code == 403
    manager = auth(site.post("/api/analytics/login", json={
        "email": name, "password": name, "new_password": uuid4().hex
    }).json())
    viewers = "/api/analytics/viewers"
    assert site.post(viewers, headers=manager).status_code == 201
    assert site.get("/api/analytics/monitor", headers=manager).json()["role"] == "admin"
    assert site.patch(viewers, headers=manager, json={"username":name, "action":"disable"}).status_code == 404
    assert site.get("/api/sessions/", headers=manager).status_code == 403


def test_activity_counts_and_privacy(site, monkeypatch):
    async def stream(*args, **kwargs):
        yield "answer"

    async def work(*args, **kwargs):
        yield {"event": "answer", "text": "answer"}

    monkeypatch.setattr(chat.openclaw, "chat_stream", stream)
    monkeypatch.setattr(chat, "run_agent_stream", work)
    data = site.post("/api/auth/register", json=credentials()).json()
    admin = auth(data)
    monkeypatch.setattr(settings, "analytics_admin_ids", data["user_id"])
    get = lambda: site.get("/api/analytics/monitor", headers=admin)
    start = get().json()["usage"]["totals"]
    for mode in ("talk", "work"):
        sid = site.post("/api/sessions/", headers=admin).json()["id"]
        body = {"session_id": sid, "message": "demo-private-question", "mode": mode}
        assert site.post("/api/chat/stream", headers=admin, json=body).status_code == 200
    assert site.post("/api/chat/stream", headers=admin, json=dict(body, session_id="missing")).status_code == 404
    for path in ("files", "library"):
        assert site.post(f"/api/{path}/upload", headers=admin,
                         files={"file": ("secret-name.txt", b"test")}).status_code == 201
    result = get()
    assert "secret-name" not in result.text and "demo-private-question" not in result.text
    end = result.json()["usage"]["totals"]
    assert [end[k] - start[k] for k in ("chat", "work", "uploads")] == [1, 1, 2]


def test_alerts_open_once_and_recover():
    monitor = Monitor()
    for i in range(20):
        monitor.observe(500 if i == 0 else 200, 25)
    point = dict(time="a", db_ms=None, **monitor.traffic())
    monitor.evaluate(point)
    monitor.evaluate(dict(point, time="b"))
    assert set(monitor.active) == {"db", "api_errors"}
    monitor.evaluate(dict(point, time="c", db_ms=2, error_pct=0))
    assert not monitor.active
    assert len(monitor.incidents) == 2 and all(e["end"] == "c" for e in monitor.incidents)


def test_ready_failure_and_watchdog(site, monkeypatch):
    assert site.get("/api/health/ready").status_code == 200

    async def offline():
        raise OSError("offline")
    monkeypatch.setattr("app.main.probe_database", offline)
    assert site.get("/api/health/ready").status_code == 503
    def unavailable(*args, **kwargs):
        raise OSError("offline")
    monkeypatch.setattr(monitor_site, "urlopen", unavailable)
    assert monitor_site.check("https://example.org", 1) == ["homepage", "database_or_api"]
