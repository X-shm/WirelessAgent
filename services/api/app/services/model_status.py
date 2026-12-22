"""Allowlisted service settings and recent completed responses, scoped to this API worker."""
import asyncio
from collections import deque
from datetime import datetime, timezone
import os
from pathlib import Path
from time import monotonic

from app.config import settings
from app.services.model_inspection import gateway_file, provider, safe_model
from app.services.model_router import model_router
from app.services.monitoring import notify_dashboard, utc_stamp
from app.services.protocol_aux import resolve_aux_llm


class ResponseWindow:
    """One bucket per second. Never retain a message, identifier, endpoint or key."""
    def __init__(self):
        self.rows = deque(maxlen=301)

    def observed(self, name, search):
        tick = int(monotonic())
        if not self.rows or self.rows[-1][0] != tick:
            self.rows.append([tick, 0, 0, None, None])
        row = self.rows[-1]
        row[1] += 1
        row[2] += int(search)
        row[3:] = [safe_model(name), utc_stamp()]
        notify_dashboard()

    def summary(self):
        cutoff = int(monotonic()) - 300
        while self.rows and self.rows[0][0] <= cutoff:
            self.rows.popleft()
        last = self.rows[-1] if self.rows else [None] * 5
        return {"completed": sum(r[1] for r in self.rows), "search_requests": sum(r[2] for r in self.rows),
                "returned": last[3], "at": last[4]}


responses = ResponseWindow()


def observe_default(base_url, model, key, returned, tools):
    # An arbitrary user endpoint must never become evidence about the website's gateway.
    try:
        if (base_url != settings.openclaw_base_url.rstrip("/") or model != settings.openclaw_model
                or key != settings.openclaw_api_key):
            return
        search = any(isinstance(t, dict) and t.get("type") == "deepseek_web_search" for t in tools or [])
        responses.observed(returned, search)
    except Exception:
        # A diagnostic must not interrupt model generation.
        return


def read_gateway():
    if provider(settings.openclaw_base_url) != "local":
        return {"status": "not_local"}
    # Only use the service account's own config or the operator's explicit path.
    # The web API never inspects other processes or opens an SSH connection.
    state = os.getenv("OPENCLAW_STATE_DIR") or str(Path.home() / ".openclaw")
    config = os.getenv("MONITOR_OPENCLAW_CONFIG_PATH") or os.getenv("OPENCLAW_CONFIG_PATH")
    path = Path(config) if config else Path(state) / "openclaw.json"
    return gateway_file(path) if path.is_absolute() else {"status": "unavailable"}


_cache = None
_lock = asyncio.Lock()


async def model_report():
    global _cache
    now = monotonic()
    if _cache is None or now >= _cache[0]:
        async with _lock:
            if _cache is None or now >= _cache[0]:
                try:
                    gateway = await asyncio.wait_for(asyncio.to_thread(read_gateway), timeout=1.5)
                except Exception:
                    gateway = {"status": "unavailable"}
                _cache = (monotonic() + 10, gateway, utc_stamp())
    aux = resolve_aux_llm()
    try:
        work = safe_model(model_router.resolve(mode="work")[0].model)
        pool = [safe_model(m.model) for m in model_router._pool()[:12]]
    except (TypeError, AttributeError, ValueError, IndexError):
        work, pool = None, None
    return {
        "source": "runtime", "checked_at": _cache[2], "gateway": _cache[1],
        "default": safe_model(settings.openclaw_model), "endpoint": provider(settings.openclaw_base_url),
        "aux": safe_model(aux.get("model")), "aux_active": bool(aux.get("model")),
        "work": work, "pool": pool, "web": bool(settings.protocol_fallback_web_search_enabled),
        "recent": responses.summary(),
    }


def inspection_preview(raw):
    """Validate a local operator snapshot without ever echoing unknown JSON fields."""
    if not isinstance(raw, dict) or raw.get("source") != "inspection":
        raise ValueError("expected a read-only inspection")
    stamp = datetime.fromisoformat(raw["checked_at"])
    if stamp.tzinfo is None or (stamp - datetime.now(timezone.utc)).total_seconds() > 90:
        raise ValueError("invalid timestamp")
    gateway = raw.get("gateway") or {}
    status = gateway.get("status")
    target = raw.get("endpoint")
    pool = raw.get("pool")
    return {
        "source": "inspection", "checked_at": stamp.isoformat(),
        "running": raw.get("running") is True, "newer_env": raw.get("newer_env") is True,
        "default": safe_model(raw.get("default")), "endpoint": target if target in (
            "local", "DeepSeek", "Moonshot", "OpenAI", "DashScope", "custom") else "unknown",
        "model_source": raw.get("model_source") if raw.get("model_source") in ("process", "file") else "unknown",
        "pool": [safe_model(v) for v in pool[:12]] if isinstance(pool, list) else None,
        "aux": safe_model(raw.get("aux")), "web": raw.get("web") if type(raw.get("web")) is bool else None,
        "gateway": {"status": status if status in ("process_config", "file_only", "multiple", "not_local") else "unavailable",
                    "default": safe_model(gateway.get("default")), "agent": safe_model(gateway.get("agent")),
                    "fallbacks": [safe_model(v) for v in (gateway.get("fallbacks") or [])[:10]]},
    }
