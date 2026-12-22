"""Only synthetic model services are used in these tests."""
import asyncio
import json
import httpx
import pytest

from app.config import settings
from app.services import model_status as status, model_inspection as check
from app.services.openclaw_client import OpenClawClient


def test_inspection_redaction_and_separation(tmp_path):
    p = tmp_path / "openclaw.json"
    p.write_text(json.dumps({"agents": {
        "defaults": {"model": {"primary": "deepseek/deepseek-v4-pro", "fallbacks": ["moonshot/kimi-k2.6"]}},
        "list": [{"default": True, "model": "qwen/qwen-flash", "key": "private"}]},
        "secret": "private"}))
    gateway = check.gateway_file(p)
    assert gateway["default"] == "deepseek-v4-pro"
    assert gateway["agent"] == "qwen-flash"
    assert gateway["fallbacks"] == ["kimi-k2.6"]
    raw = {"source": "inspection", "checked_at": "2026-01-01T12:00:00+00:00", "gateway": gateway,
           "default": "openclaw/default", "endpoint": "https://private", "extra": "private",
           "pool": ["<script>", "sk-private", "deepseek-chat"], "web": None}
    result = status.inspection_preview(raw)
    assert "private" not in json.dumps(result)
    assert result["pool"] == [None, None, "deepseek-chat"]
    assert result["web"] is None and "recent" not in result
    with pytest.raises(ValueError):
        status.inspection_preview({**raw, "source": "runtime"})
    p.write_text("{")
    assert check.gateway_file(p)["status"] == "unavailable"


def test_model_snapshot_refresh_and_file_loss(tmp_path, monkeypatch):
    monkeypatch.setattr(status, "_cache", None)
    monkeypatch.setattr(settings, "openclaw_base_url", "http://127.0.0.1:18789/v1")
    monkeypatch.setattr(settings, "openclaw_model", "openclaw/default")
    monkeypatch.setattr(settings, "model_pool", [
        dict(name="private", model="deepseek-chat", base_url="https://private", api_key="private", tags=["work"])
    ])
    p = tmp_path / "gateway.json"
    monkeypatch.setenv("MONITOR_OPENCLAW_CONFIG_PATH", str(p))
    p.write_text(json.dumps({"agents": {"defaults": {"model": "deepseek/deepseek-v4-pro"}}}))
    clock = [1.]
    monkeypatch.setattr(status, "monotonic", lambda: clock[0])
    result = asyncio.run(status.model_report())
    assert result["source"] == "runtime" and result["default"] == "openclaw/default"
    assert result["gateway"]["agent"] == "deepseek-v4-pro"
    assert result["work"] == "deepseek-chat" and "private" not in json.dumps(result)
    clock[0] += 12
    p.write_text(json.dumps({"agents": {"defaults": {"model": "kimi-k2.6"}}}))
    assert asyncio.run(status.model_report())["gateway"]["default"] == "kimi-k2.6"
    p.unlink()
    clock[0] += 12
    assert asyncio.run(status.model_report())["gateway"] == {"status": "unavailable"}


def test_only_completed_default_responses_count(monkeypatch):
    window = status.ResponseWindow()
    monkeypatch.setattr(status, "responses", window)
    client = OpenClawClient()
    clock = [50.]
    monkeypatch.setattr(status, "monotonic", lambda: clock[0])
    def answer(request):
        if json.loads(request.content)["stream"]:
            return httpx.Response(200, text='data: {"model":"openclaw/default","choices":[{"delta":{"content":"word"}}]}\n\ndata: [DONE]\n\n')
        return httpx.Response(200, json={"model": "deepseek-v4-pro", "choices": [{"message": {"content": "private"}}]})
    transport = httpx.MockTransport(answer)
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=transport, **kw))

    async def run():
        await client.chat([], api_base_url="https://private", model=client.model)
        await client.chat([], api_key="private")
        assert window.summary()["completed"] == 0
        await client.chat([], tools=[{"type": "deepseek_web_search"}])
        assert window.summary()["returned"] == "deepseek-v4-pro"
        assert [word async for word in client.chat_stream([])] == ["word"]
        report = window.summary()
        assert report["completed"] == 2 and report["search_requests"] == 1
        assert report["returned"] == "openclaw/default" and "private" not in json.dumps(report)
        clock[0] += 301
        assert window.summary()["completed"] == 0 and window.summary()["returned"] is None

    asyncio.run(run())
