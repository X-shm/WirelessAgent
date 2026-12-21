"""Unit tests for exact-match 3GPP protocol QA cache."""

import asyncio
from datetime import timedelta

from app.config import settings
from app.models.base import utcnow
from app.services import protocol_cache as cache


def test_normalize_and_cache_key_isolation():
    assert cache.normalize_cache_query("  5G 计费架构？ ") == "5g 计费架构"
    assert cache.normalize_cache_query("TS 23．501 网络切片。") == "ts 23.501 网络切片"

    indexed_v1 = {"collection": "col_a", "index_metadata": {"fingerprint": "fp1"}}
    indexed_v2 = {"collection": "col_a", "index_metadata": {"fingerprint": "fp2"}}
    base_inputs = {"model": "openclaw/default", "prompt": "sys"}

    # Equivalent punctuation/spacing maps to identical key
    k1 = cache.build_cache_key("5G 计费架构？", indexed=indexed_v1, inputs=base_inputs)
    k2 = cache.build_cache_key("  5g   计费架构 ", indexed=indexed_v1, inputs=base_inputs)
    assert k1 == k2

    # Different index fingerprint -> different key (auto-invalidation)
    k_fp2 = cache.build_cache_key("5G 计费架构", indexed=indexed_v2, inputs=base_inputs)
    assert k_fp2 != k1

    # Different explicit Release/version -> different key (never cross-version hit)
    k_r17 = cache.build_cache_key("Only TS 29.512 Rel-17 Create", indexed=indexed_v1, inputs=base_inputs)
    k_r19 = cache.build_cache_key("Only TS 29.512 Rel-19 Create", indexed=indexed_v1, inputs=base_inputs)
    assert k_r17 != k_r19

    # Different retrieval parameters -> different key (auto-invalidation on config tuning)
    k_param = cache.build_cache_key(
        "5G 计费架构",
        indexed={**indexed_v1, "parameters": {"context_top_k": 8}},
        inputs=base_inputs,
    )
    assert k_param != k1

    # Missing fingerprint refuses caching (cannot guarantee invalidation on rebuild)
    assert cache.build_cache_key("5G 计费架构", indexed={"collection": "col_a", "index_metadata": {}}, inputs=base_inputs) is None

    # Different model or prompt -> different key
    k_other_model = cache.build_cache_key("5G 计费架构", indexed=indexed_v1, inputs={"model": "other", "prompt": "sys"})
    assert k_other_model != k1


def test_is_cacheable_request_hard_guards(monkeypatch):
    monkeypatch.setattr(settings, "protocol_qa_cache_enabled", True)
    ok = {"query": "5G charging", "messages": [{"role": "user", "content": "5G charging"}], "files": []}
    assert cache.is_cacheable_request(ok)

    # Rejects attachments, multi-turn history, BYOK base_url/key, and disabled flag
    assert not cache.is_cacheable_request({**ok, "files": [{"name": "a.pdf"}]})
    assert not cache.is_cacheable_request({**ok, "messages": [{"role": "user", "content": "q1"}, {"role": "assistant", "content": "a1"}, {"role": "user", "content": "q2"}]})
    assert not cache.is_cacheable_request({**ok, "base_url": "https://byok.example/v1"})
    assert not cache.is_cacheable_request(ok, api_key="sk-user-byok")

    monkeypatch.setattr(settings, "protocol_qa_cache_enabled", False)
    assert not cache.is_cacheable_request(ok)


def test_pluggable_store_and_write_guards(monkeypatch):
    monkeypatch.setattr(settings, "protocol_qa_cache_enabled", True)

    class MemoryStore:
        def __init__(self):
            self.data = {}

        async def get(self, cache_key: str):
            item = self.data.get(cache_key)
            if not item or item["expires_at"] <= utcnow():
                return None
            return {
                "answer": item["answer"],
                "citations": item["citations"],
                "context_chunk_ids": item["context_chunk_ids"],
            }

        async def set(self, cache_key: str, entry: dict, *, ttl_seconds: int):
            self.data[cache_key] = {**entry, "expires_at": utcnow() + timedelta(seconds=ttl_seconds)}

    store = MemoryStore()
    cache.set_protocol_cache_store(store)
    try:
        indexed = {"collection": "col_a", "index_metadata": {"fingerprint": "fp1"}}
        citations = [{"marker": "S1", "chunk_id": "c1", "spec": "3GPP TS 32.240"}]

        # Uncited or too-short answers are never cached
        assert not asyncio.run(
            cache.save_protocol_cache(
                "k1", query="5G charging", indexed=indexed, model="m",
                answer="Long enough answer without any citations at all.", citations=[], context_chunk_ids=["c1"],
            )
        )
        assert not asyncio.run(
            cache.save_protocol_cache(
                "k1", query="5G charging", indexed=indexed, model="m",
                answer="Too short [S1]", citations=citations, context_chunk_ids=["c1"],
            )
        )

        # Valid cited answer is saved and retrieved
        saved = asyncio.run(
            cache.save_protocol_cache(
                "k1", query="5G charging", indexed=indexed, model="m",
                answer="5G charging architecture is defined in TS 32.240 〔S1〕.",
                citations=citations, context_chunk_ids=["c1"],
            )
        )
        assert saved
        hit = asyncio.run(cache.lookup_protocol_cache("k1"))
        assert hit == {
            "answer": "5G charging architecture is defined in TS 32.240 〔S1〕.",
            "citations": citations,
            "context_chunk_ids": ["c1"],
        }

        # Backend failure fails open (returns None / False, never raises)
        class BrokenStore:
            async def get(self, cache_key: str):
                raise RuntimeError("db down")

            async def set(self, cache_key: str, entry: dict, *, ttl_seconds: int):
                raise RuntimeError("db down")

        cache.set_protocol_cache_store(BrokenStore())
        assert asyncio.run(cache.lookup_protocol_cache("k1")) is None
        assert not asyncio.run(
            cache.save_protocol_cache(
                "k1", query="5G charging", indexed=indexed, model="m",
                answer="5G charging architecture is defined in TS 32.240 〔S1〕.",
                citations=citations, context_chunk_ids=["c1"],
            )
        )
    finally:
        cache.set_protocol_cache_store(None)


def test_db_protocol_cache_store_roundtrip_and_expiry(tmp_path, monkeypatch):
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from app.models.base import Base
    from app.models.protocol_qa_cache import ProtocolQaCache

    db_url = f"sqlite+aiosqlite:///{tmp_path / 'cache_test.db'}"
    test_engine = create_async_engine(db_url)
    test_session = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(cache, "async_session", test_session)

    async def run():
        async with test_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        store = cache.DbProtocolCacheStore()
        citations = [{"marker": "S1", "chunk_id": "c1", "spec": "3GPP TS 32.240"}]
        entry = {
            "normalized_query": "5g charging",
            "collection": "col_v3",
            "fingerprint": "fp123",
            "model": "openclaw/default",
            "answer": "5G charging architecture is defined in TS 32.240 〔S1〕.",
            "citations": citations,
            "context_chunk_ids": ["c1"],
        }
        await store.set("db-key-1", entry, ttl_seconds=3600)
        hit1 = await store.get("db-key-1")
        assert hit1 is not None and hit1["answer"] == entry["answer"]
        hit2 = await store.get("db-key-1")
        assert hit2 is not None

        async with test_session() as db:
            row = await db.get(ProtocolQaCache, "db-key-1")
            assert row.hit_count == 2

        # Overwrite/refresh resets hit_count to 0 and updates answer
        await store.set("db-key-1", {**entry, "answer": "Updated 5G charging architecture in TS 32.240 〔S1〕."}, ttl_seconds=7200)
        async with test_session() as db:
            row = await db.get(ProtocolQaCache, "db-key-1")
            assert row.hit_count == 0
            assert row.answer.startswith("Updated 5G")
            row.expires_at = utcnow() - timedelta(seconds=5)
            await db.commit()

        # Conditional get evicts expired row
        assert await store.get("db-key-1") is None
        async with test_session() as db:
            assert await db.get(ProtocolQaCache, "db-key-1") is None

        # Batched prune_expired cleans up orphaned expired entries
        await store.set("db-key-2", entry, ttl_seconds=3600)
        async with test_session() as db:
            row2 = await db.get(ProtocolQaCache, "db-key-2")
            row2.expires_at = utcnow() - timedelta(seconds=10)
            await db.commit()
        pruned = await store.prune_expired(limit=50)
        assert pruned == 1
        await test_engine.dispose()

    asyncio.run(run())


def test_protocol_run_end_to_end_cache_miss_then_hit(monkeypatch):
    import json
    from types import SimpleNamespace
    from fastapi.testclient import TestClient
    from sqlalchemy import select
    from app.database import async_session as app_async_session
    from app.main import app
    from app.models.message import Message, MessageRole
    from app.models.protocol_search_log import ProtocolSearchLog
    from app.routes import chat
    from app.services import protocol_run
    from app.services.protocol_retrieval import retrieval_parameters

    monkeypatch.setattr(settings, "protocol_qa_cache_enabled", True)
    monkeypatch.setattr(chat.limiter, "enabled", False)
    monkeypatch.setattr(protocol_run, "chroma", SimpleNamespace(client=None))
    monkeypatch.setattr(
        protocol_run,
        "open_protocol_index",
        lambda _: SimpleNamespace(name="3gpp_protocol_qwen_v1_" + "f" * 24, metadata={"fingerprint": "fp-e2e-cache-test"}),
    )

    retrieve_calls = 0
    gen_calls = 0

    async def fake_retrieve(query, **kwargs):
        nonlocal retrieve_calls
        retrieve_calls += 1
        return {
            "query": query,
            "index_metadata": {"fingerprint": "fp-e2e-cache-test"},
            "parameters": retrieval_parameters(),
            "trace": {"dense": [], "bm25": [], "rrf": [], "rerank": [{"chunk_id": "r17", "rank": 1, "score": 0.95}]},
            "evidence": [{
                "chunk_id": "r17",
                "text": "The SMF shall send POST /sm-policies.",
                "metadata": {
                    "document_id": "3GPP_TS_29.512_Rel-17_v17.6.0",
                    "spec": "3GPP TS 29.512",
                    "release": "17",
                    "version": "17.6.0",
                    "clause": "4.2.2.2",
                    "pdf_page_start": 20,
                    "official_url": "https://www.etsi.org/deliver/etsi_ts/129500_129599/129512/17.06.00_60/ts_129512v170600p.pdf",
                    "authority": "normative",
                    "content_type": "procedure_step",
                },
            }],
        }

    async def fake_generate(_, **kwargs):
        nonlocal gen_calls
        gen_calls += 1
        yield "The SMF creates an SM policy association using POST /sm-policies [S1]."

    monkeypatch.setattr(protocol_run, "retrieve_protocol_evidence", fake_retrieve)
    monkeypatch.setattr(chat.openclaw, "chat_stream", fake_generate)

    def send_in_new_session(client, headers, text):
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

    with TestClient(app) as client:
        from uuid import uuid4
        headers = {"Authorization": f"Bearer {client.post('/api/auth/guest').json()['access_token']}"}
        unique_q = f"Explain Npcf_SMPolicyControl_Create cache e2e {uuid4().hex[:8]}"

        # 1st standalone request: cache miss -> runs retrieval & generation and populates DB cache
        sid1, events1 = send_in_new_session(client, headers, unique_q)
        done1 = events1[-1]
        assert done1["status"] == "complete"
        assert done1["citations"] and done1["citations"][0]["chunk_id"] == "r17"
        assert (retrieve_calls, gen_calls) == (1, 1)

        # 2nd standalone request (punctuation/spacing variation): cache hit -> 0 retrieval, 0 LLM calls
        sid2, events2 = send_in_new_session(client, headers, f"  {unique_q}？ ")
        done2 = events2[-1]
        assert done2["status"] == "complete"
        assert (retrieve_calls, gen_calls) == (1, 1)
        assert done2["citations"] == done1["citations"]
        tokens2 = "".join(e.get("token", "") for e in events2 if "token" in e)
        assert "POST /sm-policies" in tokens2 and "〔S1〕" in tokens2

        async def verify_db():
            async with app_async_session() as db:
                log1 = await db.get(ProtocolSearchLog, done1["request_id"])
                log2 = await db.get(ProtocolSearchLog, done2["request_id"])
                assert not (log1.retrieval or {}).get("cache_hit")
                assert (log2.retrieval or {}).get("cache_hit") is True
                assert (log2.retrieval or {}).get("context_chunk_ids") == ["r17"]
                msg2 = (
                    await db.scalars(
                        select(Message).where(Message.session_id == sid2, Message.role == MessageRole.assistant)
                    )
                ).first()
                assert msg2 is not None and "POST /sm-policies" in msg2.content
                assert (msg2.tool_calls or {}).get("citations") == done1["citations"]

        client.portal.call(verify_db)
