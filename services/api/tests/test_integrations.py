"""Supabase / Redis 集成工具单测（不访问真实服务）。"""
import asyncio

from pydantic import SecretStr

from app.agent.tools import integrations
from app.agent.tools.registry import ToolContext
from app.config import settings


def test_supabase_unconfigured(monkeypatch):
    monkeypatch.setattr(settings, "supabase_url", "")
    monkeypatch.setattr(settings, "supabase_key", SecretStr(""))
    res = asyncio.run(integrations._supabase_query({"table": "todos"}, ToolContext(user_id="u")))
    assert "未配置" in res["error"]


def test_supabase_select(monkeypatch):
    calls = {}

    async def fake_http(method, url, headers, params=None, json_body=None):
        calls.update(method=method, url=url, headers=headers, params=params, json_body=json_body)
        return 200, [{"id": 1, "title": "demo"}]

    monkeypatch.setattr(settings, "supabase_url", "https://x.supabase.co/")
    monkeypatch.setattr(settings, "supabase_key", SecretStr("secret-key"))
    monkeypatch.setattr(integrations, "_supabase_http", fake_http)

    res = asyncio.run(
        integrations._supabase_query(
            {"table": "todos", "operation": "select", "filters": {"done": "false"}, "limit": 10, "select": "id,title"},
            ToolContext(user_id="u"),
        )
    )
    assert res["status"] == 200
    assert res["data"] == [{"id": 1, "title": "demo"}]
    assert calls["method"] == "GET"
    assert calls["url"] == "https://x.supabase.co/rest/v1/todos"
    assert calls["params"]["done"] == "eq.false"
    assert calls["params"]["limit"] == 10
    assert calls["params"]["select"] == "id,title"
    assert calls["headers"]["apikey"] == "secret-key"


def test_supabase_update_and_delete_require_filters(monkeypatch):
    monkeypatch.setattr(settings, "supabase_url", "https://x.supabase.co")
    monkeypatch.setattr(settings, "supabase_key", SecretStr("k"))

    for op in ("update", "delete"):
        args = {"table": "todos", "operation": op}
        if op == "update":
            args["data"] = {"done": True}
        res = asyncio.run(integrations._supabase_query(args, ToolContext(user_id="u")))
        assert "禁止全表操作" in res["error"]


def test_supabase_insert(monkeypatch):
    calls = {}

    async def fake_http(method, url, headers, params=None, json_body=None):
        calls.update(method=method, json_body=json_body)
        return 201, [{"id": 2}]

    monkeypatch.setattr(settings, "supabase_url", "https://x.supabase.co")
    monkeypatch.setattr(settings, "supabase_key", SecretStr("k"))
    monkeypatch.setattr(integrations, "_supabase_http", fake_http)

    res = asyncio.run(
        integrations._supabase_query(
            {"table": "todos", "operation": "insert", "data": {"title": "new"}}, ToolContext(user_id="u")
        )
    )
    assert res["status"] == 201
    assert calls["method"] == "POST"
    assert calls["json_body"] == [{"title": "new"}]


def test_supabase_rejects_bad_table(monkeypatch):
    monkeypatch.setattr(settings, "supabase_url", "https://x.supabase.co")
    monkeypatch.setattr(settings, "supabase_key", SecretStr("k"))
    res = asyncio.run(integrations._supabase_query({"table": "drop table; --"}, ToolContext(user_id="u")))
    assert "非法" in res["error"]


def test_redis_unconfigured(monkeypatch):
    monkeypatch.setattr(settings, "redis_url", SecretStr(""))
    res = asyncio.run(integrations._redis_op({"op": "ping"}, ToolContext(user_id="u")))
    assert "未配置" in res["error"]


class _FakeRedis:
    def __init__(self):
        self.store = {}
        self.closed = False

    async def ping(self):
        return True

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value, ex=None):
        self.store[key] = value
        return True

    async def delete(self, key):
        return 1 if self.store.pop(key, None) is not None else 0

    async def ttl(self, key):
        return -1

    async def exists(self, key):
        return 1 if key in self.store else 0

    async def keys(self, pattern):
        return list(self.store)

    async def scan(self, cursor=0, match=None, count=100):
        return 0, list(self.store)

    async def hget(self, key, field):
        return None

    async def hset(self, key, field, value):
        return 1

    async def incr(self, key):
        self.store[key] = int(self.store.get(key, 0)) + 1
        return self.store[key]

    async def lrange(self, key, start, stop):
        return []

    async def llen(self, key):
        return 0

    async def aclose(self):
        self.closed = True


def test_redis_ops(monkeypatch):
    fake = _FakeRedis()
    monkeypatch.setattr(settings, "redis_url", SecretStr("redis://localhost:6379/0"))
    monkeypatch.setattr(integrations, "_redis_connect", lambda url: fake)

    ctx = ToolContext(user_id="u")
    res = asyncio.run(integrations._redis_op({"op": "set", "key": "k", "value": "v", "ex": 60}, ctx))
    assert res["result"] is True and fake.store["k"] == "v"
    res = asyncio.run(integrations._redis_op({"op": "get", "key": "k"}, ctx))
    assert res["result"] == "v"
    res = asyncio.run(integrations._redis_op({"op": "incr", "key": "n"}, ctx))
    assert res["result"] == 1
    res = asyncio.run(integrations._redis_op({"op": "unknown"}, ctx))
    assert "不支持" in res["error"]
    assert fake.closed


def test_integrations_registered():
    from app.agent.tools import build_default_registry

    reg = build_default_registry()
    assert reg.get("supabase_query") is not None
    assert reg.get("redis_op") is not None
