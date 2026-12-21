"""End-to-end tests for degraded web-search / general-knowledge fallback on unindexed or insufficient queries."""

import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient

from app.config import settings
from app.database import async_session
from app.main import app
from app.models.protocol_search_log import ProtocolSearchLog
from app.routes import chat
from app.services import protocol_run
from app.services.protocol_retrieval import retrieval_parameters
from app.services.protocol_scope import ProtocolScopeUnavailable


def _send(client, headers, text):
    sid = client.post("/api/sessions", headers=headers, json={"mode": "work"}).json()["id"]
    with client.stream(
        "POST",
        "/api/chat/stream",
        headers=headers,
        json={"session_id": sid, "message": text, "mode": "work", "tool": "search"},
    ) as resp:
        assert resp.status_code == 200
        events = [json.loads(line[6:]) for line in resp.iter_lines() if line.startswith("data: ")]
    return sid, events


def test_unindexed_soft_spec_degrades_to_deepseek_web_search_with_notice(monkeypatch):
    monkeypatch.setattr(settings, "protocol_fallback_web_search_enabled", True)
    monkeypatch.setattr(chat.limiter, "enabled", False)
    monkeypatch.setattr(protocol_run, "chroma", SimpleNamespace(client=None))
    monkeypatch.setattr(
        protocol_run,
        "open_protocol_index",
        lambda _: SimpleNamespace(name="3gpp_protocol_qwen_v1_" + "e" * 24, metadata={"fingerprint": "fp-fallback-1"}),
    )

    async def fake_retrieve(query, *, collection, step, **kwargs):
        async def resolve():
            return {
                "requested": [{"spec": "3GPP TS 38.331", "release": None, "version": None}],
                "document_ids": [],
                "missing": [{"spec": "3GPP TS 38.331", "release": None, "version": None}],
                "available_versions": {"3GPP TS 38.331": []},
            }
        await step("scope", resolve)
        raise ProtocolScopeUnavailable()

    seen_tools = []

    async def fake_generate(_, **kwargs):
        seen_tools.append(kwargs.get("tools"))
        yield "RRC Reconfiguration updates radio bearers [S1]."

    monkeypatch.setattr(protocol_run, "retrieve_protocol_evidence", fake_retrieve)
    monkeypatch.setattr(chat.openclaw, "chat_stream", fake_generate)

    with TestClient(app) as client:
        headers = {"Authorization": f"Bearer {client.post('/api/auth/guest').json()['access_token']}"}
        _, events = _send(client, headers, f"Explain RRC reconfiguration in TS 38.331 ({uuid4().hex[:6]})")
        done = events[-1]
        assert done["status"] == "complete"
        assert done["citations"] == []
        assert seen_tools == [[{"type": "deepseek_web_search", "name": "deepseek_web_search"}]]

        text = "".join(e.get("token", "") for e in events if "token" in e)
        assert "尚未收录 3GPP TS 38.331" in text
        assert "RRC Reconfiguration updates radio bearers" in text
        assert "[S1]" not in text and "〔S1〕" not in text

        async def check_log():
            async with async_session() as db:
                log = await db.get(ProtocolSearchLog, done["request_id"])
                assert log.retrieval["degraded_fallback"] is True
                assert log.retrieval["fallback_reason"] == "unindexed_spec"
                assert log.retrieval["missing_specs"] == ["3GPP TS 38.331"]

        client.portal.call(check_log)


def test_insufficient_evidence_degrades_and_retries_without_tools_on_4xx(monkeypatch):
    monkeypatch.setattr(settings, "protocol_fallback_web_search_enabled", True)
    monkeypatch.setattr(chat.limiter, "enabled", False)
    monkeypatch.setattr(protocol_run, "chroma", SimpleNamespace(client=None))
    monkeypatch.setattr(
        protocol_run,
        "open_protocol_index",
        lambda _: SimpleNamespace(name="3gpp_protocol_qwen_v1_" + "d" * 24, metadata={"fingerprint": "fp-fallback-2"}),
    )

    async def fake_retrieve(query, **kwargs):
        return {
            "query": query,
            "index_metadata": {"fingerprint": "fp-fallback-2"},
            "parameters": retrieval_parameters(),
            "trace": {"dense": [], "bm25": [], "rrf": [], "rerank": [{"chunk_id": "low1", "rank": 1, "score": 0.08}]},
            "evidence": [{
                "chunk_id": "low1",
                "text": "Unrelated passage.",
                "metadata": {
                    "document_id": "TS23501-V19.9.0",
                    "spec": "3GPP TS 23.501",
                    "release": 19,
                    "version": "19.9.0",
                    "clause": "1",
                    "pdf_page_start": 1,
                    "official_url": "https://www.etsi.org/deliver/etsi_ts/123500_123599/123501/19.09.00_60/ts_123501v190900p.pdf",
                },
            }],
        }

    calls = []

    async def fake_generate(_, **kwargs):
        calls.append(kwargs.get("tools"))
        if kwargs.get("tools"):
            req = httpx.Request("POST", "https://gateway.invalid/v1/chat/completions")
            resp = httpx.Response(400, json={"error": "unsupported tool type"}, request=req)
            raise httpx.HTTPStatusError("400", request=req, response=resp)
        yield "6G terahertz channel research is still pre-standardization."

    monkeypatch.setattr(protocol_run, "retrieve_protocol_evidence", fake_retrieve)
    monkeypatch.setattr(chat.openclaw, "chat_stream", fake_generate)

    with TestClient(app) as client:
        headers = {"Authorization": f"Bearer {client.post('/api/auth/guest').json()['access_token']}"}
        _, events = _send(client, headers, f"6G terahertz channel model ({uuid4().hex[:6]})")
        done = events[-1]
        assert done["status"] == "complete"
        assert done["citations"] == []
        assert calls == [[{"type": "deepseek_web_search", "name": "deepseek_web_search"}], None]

        text = "".join(e.get("token", "") for e in events if "token" in e)
        assert "未检索到足够直接的原文证据" in text
        assert "6G terahertz channel research" in text

        async def check_log():
            async with async_session() as db:
                log = await db.get(ProtocolSearchLog, done["request_id"])
                assert log.retrieval["degraded_fallback"] is True
                assert log.retrieval["fallback_reason"] == "insufficient_evidence"
                # Tool-less fallback happens inside the same generation attempt (attempts == 1)
                assert log.retrieval["attempts"]["generation"] == 1

        client.portal.call(check_log)


def test_explicit_only_unindexed_spec_stays_strictly_rejected(monkeypatch):
    monkeypatch.setattr(settings, "protocol_fallback_web_search_enabled", True)
    monkeypatch.setattr(chat.limiter, "enabled", False)
    monkeypatch.setattr(protocol_run, "chroma", SimpleNamespace(client=None))
    monkeypatch.setattr(
        protocol_run,
        "open_protocol_index",
        lambda _: SimpleNamespace(name="3gpp_protocol_qwen_v1_" + "c" * 24, metadata={"fingerprint": "fp-fallback-3"}),
    )

    async def fake_retrieve(query, *, collection, step, **kwargs):
        async def resolve():
            return {
                "requested": [{"spec": "3GPP TS 38.331", "release": None, "version": None}],
                "document_ids": [],
                "missing": [{"spec": "3GPP TS 38.331", "release": None, "version": None}],
                "available_versions": {"3GPP TS 38.331": []},
            }
        await step("scope", resolve)
        raise ProtocolScopeUnavailable()

    gen_calls = 0

    async def fake_generate(_, **kwargs):
        nonlocal gen_calls
        gen_calls += 1
        yield "Should never be called."

    monkeypatch.setattr(protocol_run, "retrieve_protocol_evidence", fake_retrieve)
    monkeypatch.setattr(chat.openclaw, "chat_stream", fake_generate)

    with TestClient(app) as client:
        headers = {"Authorization": f"Bearer {client.post('/api/auth/guest').json()['access_token']}"}
        _, events = _send(client, headers, "Use only TS 38.331 to explain RRC.")
        done = events[-1]
        assert (done["status"], done["error_kind"]) == ("search_failed", "scope_unavailable")
        assert gen_calls == 0


def test_tool_calls_finish_reason_falls_back_and_preserves_cache_empty(monkeypatch):
    from sqlalchemy import select
    from app.models.protocol_qa_cache import ProtocolQaCache
    from app.services import openclaw_client

    monkeypatch.setattr(settings, "protocol_fallback_web_search_enabled", True)
    monkeypatch.setattr(chat.limiter, "enabled", False)
    monkeypatch.setattr(protocol_run, "chroma", SimpleNamespace(client=None))
    monkeypatch.setattr(
        protocol_run,
        "open_protocol_index",
        lambda _: SimpleNamespace(name="3gpp_protocol_qwen_v1_" + "b" * 24, metadata={"fingerprint": "fp-fallback-4"}),
    )

    async def fake_retrieve(query, **kwargs):
        return {
            "query": query,
            "index_metadata": {"fingerprint": "fp-fallback-4"},
            "parameters": retrieval_parameters(),
            "trace": {"dense": [], "bm25": [], "rrf": [], "rerank": []},
            "evidence": [],
        }

    seen_payloads = []

    def transport_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_payloads.append(body.get("tools"))
        if body.get("tools"):
            sse = (
                'data: {"choices":[{"delta":null,"finish_reason":"tool_calls"}]}\n\n'
                "data: [DONE]\n\n"
            )
            return httpx.Response(200, content=sse.encode("utf-8"), headers={"content-type": "text/event-stream"})
        sse = (
            'data: {"choices":[{"delta":{"content":"Fallback answer after tool_calls."},"finish_reason":null}]}\n\n'
            'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
            "data: [DONE]\n\n"
        )
        return httpx.Response(200, content=sse.encode("utf-8"), headers={"content-type": "text/event-stream"})

    real_client_cls = openclaw_client.httpx.AsyncClient
    monkeypatch.setattr(protocol_run, "retrieve_protocol_evidence", fake_retrieve)
    monkeypatch.setattr(
        openclaw_client.httpx,
        "AsyncClient",
        lambda **kwargs: real_client_cls(transport=httpx.MockTransport(transport_handler), **kwargs),
    )

    with TestClient(app) as client:
        headers = {"Authorization": f"Bearer {client.post('/api/auth/guest').json()['access_token']}"}
        q = f"NR SSB beam sweeping ({uuid4().hex[:6]})"
        _, events = _send(client, headers, q)
        done = events[-1]
        assert done["status"] == "complete"
        assert done["citations"] == []
        assert seen_payloads == [[{"type": "deepseek_web_search", "name": "deepseek_web_search"}], None]
        text = "".join(e.get("token", "") for e in events if "token" in e)
        assert "Fallback answer after tool_calls." in text

        async def check_no_cache():
            async with async_session() as db:
                rows = (
                    await db.scalars(
                        select(ProtocolQaCache).where(ProtocolQaCache.fingerprint == "fp-fallback-4")
                    )
                ).all()
                assert rows == []

        client.portal.call(check_no_cache)
