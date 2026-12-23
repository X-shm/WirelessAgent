"""外部数据服务集成工具：Supabase（PostgREST）与 Redis。

连接信息通过环境变量配置（SUPABASE_URL / SUPABASE_KEY / REDIS_URL），
未配置时工具返回明确提示而不是报错。只暴露白名单内的安全操作。
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

import httpx

from app.agent.tools.registry import Tool, ToolContext, ToolRegistry
from app.config import settings

_TABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_COLUMN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_SUPABASE_OPS = ("select", "insert", "update", "delete")
_REDIS_OPS = ("ping", "get", "set", "del", "ttl", "exists", "keys", "scan", "hget", "hset", "incr", "lrange", "llen")


def _secret(value: Any) -> str:
    return value.get_secret_value().strip() if hasattr(value, "get_secret_value") else str(value or "").strip()


def _supabase_config() -> tuple[str, str]:
    return settings.supabase_url.strip().rstrip("/"), _secret(settings.supabase_key)


async def _supabase_http(
    method: str, url: str, headers: dict, params: dict | None = None, json_body: Any = None
) -> tuple[int, Any]:
    """实际发出 HTTP 请求（测试可 monkeypatch）。"""
    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.request(method, url, headers=headers, params=params, json=json_body)
        try:
            body = resp.json()
        except ValueError:
            body = resp.text[:2000]
        return resp.status_code, body


def _eq_filter(name: str) -> str:
    """过滤条件 → PostgREST 查询参数名（eq.<value>）。"""
    return f"eq.{name}"


async def _supabase_query(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    base, key = _supabase_config()
    if not base or not key:
        return {"error": "Supabase 未配置：请在服务端设置 SUPABASE_URL 和 SUPABASE_KEY 环境变量"}

    table = str(args.get("table") or "").strip()
    if not _TABLE_RE.fullmatch(table):
        return {"error": "table 名称缺失或非法"}
    operation = str(args.get("operation") or "select").lower()
    if operation not in _SUPABASE_OPS:
        return {"error": f"不支持的操作 {operation}，可选：{', '.join(_SUPABASE_OPS)}"}

    filters = args.get("filters") or {}
    if not isinstance(filters, dict):
        return {"error": "filters 必须是 {列名: 值} 的对象"}
    for col in filters:
        if not _COLUMN_RE.fullmatch(str(col)):
            return {"error": f"非法列名 {col}"}

    headers = {
        "apikey": key,
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "Prefer": "return=representation",
    }
    url = f"{base}/rest/v1/{table}"

    if operation == "select":
        try:
            limit = min(max(int(args.get("limit") or 50), 1), 200)
        except (TypeError, ValueError):
            limit = 50
        params: dict[str, Any] = {"select": str(args.get("select") or "*"), "limit": limit}
        if args.get("order"):
            params["order"] = str(args["order"])
        for col, value in filters.items():
            params[col] = _eq_filter(value)
        try:
            status, body = await _supabase_http("GET", url, headers, params=params)
        except Exception as exc:  # noqa: BLE001
            return {"error": f"Supabase 请求失败: {exc}"}
        return {"status": status, "operation": "select", "table": table, "data": body}

    if operation == "insert":
        data = args.get("data")
        if isinstance(data, dict):
            data = [data]
        if not isinstance(data, list) or not data:
            return {"error": "insert 需要非空的 data（对象或对象数组）"}
        try:
            status, body = await _supabase_http("POST", url, headers, json_body=data)
        except Exception as exc:  # noqa: BLE001
            return {"error": f"Supabase 请求失败: {exc}"}
        return {"status": status, "operation": "insert", "table": table, "data": body}

    # update / delete 必须带过滤条件，防止误改全表
    if not filters:
        return {"error": f"{operation} 必须提供 filters（如 {{\"id\": \"...\"}}），禁止全表操作"}
    params = {}
    for col, value in filters.items():
        params[col] = _eq_filter(value)

    if operation == "update":
        data = args.get("data")
        if not isinstance(data, dict) or not data:
            return {"error": "update 需要非空的 data 对象"}
        try:
            status, body = await _supabase_http("PATCH", url, headers, params=params, json_body=data)
        except Exception as exc:  # noqa: BLE001
            return {"error": f"Supabase 请求失败: {exc}"}
        return {"status": status, "operation": "update", "table": table, "data": body}

    try:
        status, body = await _supabase_http("DELETE", url, headers, params=params)
    except Exception as exc:  # noqa: BLE001
        return {"error": f"Supabase 请求失败: {exc}"}
    return {"status": status, "operation": "delete", "table": table, "data": body}


def _redis_connect(url: str):
    """创建 Redis 异步客户端（测试可 monkeypatch）。"""
    import redis.asyncio as aioredis

    return aioredis.from_url(url, decode_responses=True, socket_timeout=10, socket_connect_timeout=5)


async def _redis_op(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    url = _secret(settings.redis_url)
    if not url:
        return {"error": "Redis 未配置：请在服务端设置 REDIS_URL 环境变量"}
    op = str(args.get("op") or "ping").lower()
    if op not in _REDIS_OPS:
        return {"error": f"不支持的 Redis 操作 {op}，可选：{', '.join(_REDIS_OPS)}"}

    key = args.get("key")
    if op not in {"ping", "scan", "keys"} and not key:
        return {"error": f"{op} 需要 key"}

    try:
        client = _redis_connect(url)
    except ImportError:
        return {"error": "服务端缺少 redis 依赖，请先 pip install redis"}
    except Exception as exc:  # noqa: BLE001
        return {"error": f"Redis 连接失败: {exc}"}

    try:
        result: Any
        if op == "ping":
            result = await client.ping()
        elif op == "get":
            result = await client.get(str(key))
        elif op == "set":
            if "value" not in args:
                return {"error": "set 需要 value"}
            ex = args.get("ex")
            result = await client.set(str(key), str(args["value"]), ex=int(ex) if ex is not None else None)
        elif op == "del":
            result = await client.delete(str(key))
        elif op == "ttl":
            result = await client.ttl(str(key))
        elif op == "exists":
            result = await client.exists(str(key))
        elif op == "keys":
            pattern = str(args.get("pattern") or "*")
            keys = await client.keys(pattern)
            result = list(keys)[: max(1, min(int(args.get("limit") or 50), 200))]
        elif op == "scan":
            pattern = str(args.get("pattern") or "*")
            cursor, keys = await client.scan(cursor=0, match=pattern, count=100)
            result = list(keys)[: max(1, min(int(args.get("limit") or 50), 200))]
        elif op == "hget":
            if not args.get("field"):
                return {"error": "hget 需要 field"}
            result = await client.hget(str(key), str(args["field"]))
        elif op == "hset":
            if not args.get("field"):
                return {"error": "hset 需要 field 与 value"}
            if "value" not in args:
                return {"error": "hset 需要 value"}
            result = await client.hset(str(key), str(args["field"]), str(args["value"]))
        elif op == "incr":
            result = await client.incr(str(key))
        elif op == "lrange":
            start = int(args.get("start") or 0)
            stop = int(args.get("stop") if args.get("stop") is not None else -1)
            result = await client.lrange(str(key), start, stop)
        elif op == "llen":
            result = await client.llen(str(key))
        else:  # pragma: no cover
            return {"error": f"不支持的操作 {op}"}
        return {"op": op, "key": key, "result": result}
    except Exception as exc:  # noqa: BLE001
        return {"error": f"Redis 操作失败: {exc}"}
    finally:
        try:
            await client.aclose()
        except Exception:  # noqa: BLE001
            pass


def register_integrations(reg: ToolRegistry) -> None:
    reg.register(
        Tool(
            name="supabase_query",
            description=(
                "访问 Supabase 数据库（PostgREST）：对表做 select / insert / update / delete。"
                "update/delete 必须带 filters 条件；select 支持 filters（等值）、limit、select 列、order。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "operation": {"type": "string", "enum": list(_SUPABASE_OPS), "description": "操作类型，默认 select"},
                    "table": {"type": "string", "description": "表名"},
                    "select": {"type": "string", "description": "select 时返回的列，默认 *"},
                    "filters": {"type": "object", "description": "等值过滤条件 {列名: 值}"},
                    "limit": {"type": "integer", "description": "select 返回行数，默认 50，最大 200"},
                    "order": {"type": "string", "description": "排序，如 created_at.desc"},
                    "data": {"type": "object", "description": "insert/update 的数据对象（insert 也可为数组）"},
                },
                "required": ["table"],
            },
            handler=_supabase_query,
        )
    )
    reg.register(
        Tool(
            name="redis_op",
            description=(
                "访问 Redis：支持 ping/get/set/del/ttl/exists/keys/scan/hget/hset/incr/lrange/llen 常用操作。"
                "set 可带 ex（过期秒数）。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "op": {"type": "string", "enum": list(_REDIS_OPS), "description": "操作，默认 ping"},
                    "key": {"type": "string", "description": "键名"},
                    "value": {"type": "string", "description": "set/hset 的值"},
                    "field": {"type": "string", "description": "hash 字段名（hget/hset）"},
                    "ex": {"type": "integer", "description": "set 的过期秒数（可选）"},
                    "pattern": {"type": "string", "description": "keys/scan 的匹配模式，默认 *"},
                    "limit": {"type": "integer", "description": "keys/scan 返回条数上限，默认 50"},
                    "start": {"type": "integer", "description": "lrange 起始索引"},
                    "stop": {"type": "integer", "description": "lrange 结束索引"},
                },
                "required": [],
            },
            handler=_redis_op,
        )
    )
