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
            row.expires_at = utcnow() - timedelta(seconds=5)
            await db.commit()

        assert await store.get("db-key-1") is None
        async with test_session() as db:
            assert await db.get(ProtocolQaCache, "db-key-1") is None
        await test_engine.dispose()

    asyncio.run(run())
