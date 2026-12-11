"""Tests for fast auxiliary LLM resolution and combined Chinese rewrite + intent routing."""

import asyncio
from pydantic import SecretStr

from app.config import settings
from app.services import protocol_aux, protocol_chat, protocol_router, protocol_sufficiency


def test_resolve_aux_llm_prefers_dashscope_and_explicit_override(monkeypatch):
    monkeypatch.setattr(settings, "protocol_aux_api_key", SecretStr(""))
    monkeypatch.setattr(settings, "dashscope_api_key", SecretStr("sk-dash-123"))
    monkeypatch.setattr(settings, "protocol_aux_base_url", "https://dashscope.aliyuncs.com/compatible-mode/v1")
    monkeypatch.setattr(settings, "protocol_aux_model", "qwen-flash")

    resolved = protocol_aux.resolve_aux_llm(model="openclaw/default", api_base_url="http://127.0.0.1:18789/v1", api_key="oc-key")
    assert resolved == {
        "model": "qwen-flash",
        "api_base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "api_key": "sk-dash-123",
    }

    monkeypatch.setattr(settings, "protocol_aux_api_key", SecretStr("sk-aux-override"))
    resolved2 = protocol_aux.resolve_aux_llm(model="openclaw/default", api_key="oc-key")
    assert resolved2["api_key"] == "sk-aux-override"

    monkeypatch.setattr(settings, "protocol_aux_api_key", SecretStr(""))
    monkeypatch.setattr(settings, "dashscope_api_key", SecretStr(""))
    fallback = protocol_aux.resolve_aux_llm(model="custom", api_base_url="https://example.com/v1", api_key="k")
    assert fallback == {"model": "custom", "api_base_url": "https://example.com/v1", "api_key": "k"}


def test_rewrite_and_route_chinese_query_single_call(monkeypatch):
    monkeypatch.setattr(settings, "protocol_aux_api_key", SecretStr(""))
    monkeypatch.setattr(settings, "dashscope_api_key", SecretStr("sk-dash-fast"))
    calls = []

    async def fake_chat(messages, **kwargs):
        calls.append(kwargs)
        return {
            "choices": [{
                "message": {
                    "content": '{"query":"5G charging architecture and core specifications","intent":"architecture"}'
                }
            }]
        }

    monkeypatch.setattr(protocol_chat.openclaw, "chat", fake_chat)

    res = asyncio.run(protocol_chat.rewrite_and_route_chinese_query("5G 计费架构和核心规范"))
    assert len(calls) == 1
    assert calls[0]["model"] == settings.protocol_aux_model
    assert calls[0]["api_key"] == "sk-dash-fast"
    assert res["query"] == "5G charging architecture and core specifications"
    assert res["intent"] == {"intent": "architecture", "preferred_content_types": ["architecture"]}

    # English query skips LLM entirely
    en = asyncio.run(protocol_chat.rewrite_and_route_chinese_query("Explain Npcf_SMPolicyControl_Create"))
    assert en == {"query": "Explain Npcf_SMPolicyControl_Create", "intent": None}
    assert len(calls) == 1


def test_rewrite_and_route_falls_back_on_plain_text_or_error(monkeypatch):
    monkeypatch.setattr(settings, "dashscope_api_key", SecretStr(""))

    async def plain_chat(messages, **kwargs):
        return {"choices": [{"message": {"content": "5G network slicing in TS 23.501"}}]}

    monkeypatch.setattr(protocol_chat.openclaw, "chat", plain_chat)
    res = asyncio.run(protocol_chat.rewrite_and_route_chinese_query("TS 23.501 网络切片"))
    assert res == {"query": "5G network slicing in TS 23.501", "intent": None}

    async def boom(messages, **kwargs):
        raise RuntimeError("network")

    monkeypatch.setattr(protocol_chat.openclaw, "chat", boom)
    res2 = asyncio.run(protocol_chat.rewrite_and_route_chinese_query("TS 23.501 网络切片"))
    assert res2 == {"query": "TS 23.501 网络切片", "intent": None}


def test_router_and_sufficiency_use_fast_aux_llm(monkeypatch):
    monkeypatch.setattr(settings, "protocol_aux_api_key", SecretStr(""))
    monkeypatch.setattr(settings, "dashscope_api_key", SecretStr("sk-dash-aux"))
    seen = []

    async def fake_router_chat(messages, **kwargs):
        seen.append(("router", kwargs["model"], kwargs["api_key"]))
        return {"choices": [{"message": {"content": '{"intent":"procedure"}'}}]}

    async def fake_judge_chat(messages, **kwargs):
        seen.append(("judge", kwargs["model"], kwargs["api_key"]))
        return {"choices": [{"message": {"content": '{"status":"sufficient","primary_chunk_ids":["c1"],"supporting_chunk_ids":[]}'}}]}

    monkeypatch.setattr(protocol_router.openclaw, "chat", fake_router_chat)
    r = asyncio.run(protocol_router.classify_protocol_intent("Explain PDU session establishment"))
    assert r["intent"] == "procedure"

    monkeypatch.setattr(protocol_sufficiency.openclaw, "chat", fake_judge_chat)
    j = asyncio.run(
        protocol_sufficiency.judge_protocol_evidence(
            "Explain PDU session establishment",
            [{"chunk_id": "c1", "text": "step 1", "metadata": {"spec": "TS 23.502"}}],
            allowed_ids={"c1"},
        )
    )
    assert j["status"] == "sufficient"
    assert seen == [
        ("router", settings.protocol_aux_model, "sk-dash-aux"),
        ("judge", settings.protocol_aux_model, "sk-dash-aux"),
    ]
