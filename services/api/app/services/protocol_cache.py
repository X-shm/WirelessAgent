"""Pluggable exact-match QA cache for 3GPP protocol search (PostgreSQL default, Redis-ready interface)."""

from datetime import timedelta
import hashlib
import json
import logging
import re
from typing import Protocol

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.config import settings
from app.database import async_session
from app.models.base import utcnow
from app.models.protocol_qa_cache import ProtocolQaCache
from app.services.protocol_scope import requested_protocol_scope

logger = logging.getLogger(__name__)

CACHE_SCHEMA_VERSION = 1
_EDGE_PUNCT = re.compile(r"^[\s?？。！!；;：:.,，]+|[\s?？。！!；;：:.,，]+$")
_WHITESPACE = re.compile(r"\s+")


class ProtocolCacheStore(Protocol):
    async def get(self, cache_key: str) -> dict | None: ...
    async def set(self, cache_key: str, entry: dict, *, ttl_seconds: int) -> None: ...


def normalize_cache_query(query: str) -> str:
    """Normalize punctuation/whitespace while preserving exact TS numbers, versions, clauses, and API names."""
    text = (query or "").replace("．", ".").replace("，", ",").strip()
    text = _EDGE_PUNCT.sub("", text)
    return _WHITESPACE.sub(" ", text).lower()


def is_cacheable_request(inputs: dict, api_key: str | None = None) -> bool:
    """Only standalone, attachment-free, non-BYOK protocol queries may read/write the shared QA cache."""
    if not settings.protocol_qa_cache_enabled:
        return False
    if inputs.get("files"):
        return False
    if len(inputs.get("messages") or []) > 1:
        return False
    if inputs.get("base_url") or (api_key or "").strip():
        return False
    return bool(normalize_cache_query(inputs.get("query") or ""))


def build_cache_key(query: str, *, indexed: dict, inputs: dict) -> str | None:
    """Bind cache key to normalized query, explicit scope, active index fingerprint, model, and system prompt.

    Returns None when the index has no fingerprint, since cache invalidation across rebuilds cannot be guaranteed.
    """
    normalized = normalize_cache_query(query)
    metadata = indexed.get("index_metadata") or {}
    collection = (indexed.get("collection") or "").strip()
    fingerprint = str(metadata.get("fingerprint") or "").strip()
    if not normalized or not collection or not fingerprint:
        return None
    scope = requested_protocol_scope(query)
    prompt_hash = hashlib.sha256((inputs.get("prompt") or "").encode("utf-8")).hexdigest()[:16]
    payload = {
        "v": CACHE_SCHEMA_VERSION,
        "query": normalized,
        "scope": scope,
        "collection": collection,
        "fingerprint": fingerprint,
        "parameters": indexed.get("parameters") or {},
        "model": inputs.get("model") or "",
        "prompt_hash": prompt_hash,
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class DbProtocolCacheStore:
    """Default SQLAlchemy cache store (PostgreSQL in production, SQLite in local tests)."""

    async def get(self, cache_key: str) -> dict | None:
        now = utcnow()
        async with async_session() as db:
            row = await db.get(ProtocolQaCache, cache_key)
            if row is None:
                return None
            if row.expires_at <= now:
                await db.execute(
                    delete(ProtocolQaCache).where(
                        ProtocolQaCache.cache_key == cache_key,
                        ProtocolQaCache.expires_at <= now,
                    )
                )
                await db.commit()
                return None
            if not (row.answer and row.answer.strip()) or not row.citations:
                return None
            await db.execute(
                update(ProtocolQaCache)
                .where(ProtocolQaCache.cache_key == cache_key, ProtocolQaCache.expires_at > now)
                .values(hit_count=ProtocolQaCache.hit_count + 1)
            )
            await db.commit()
            return {
                "answer": row.answer,
                "citations": list(row.citations),
                "context_chunk_ids": list(row.context_chunk_ids or []),
            }

    async def set(self, cache_key: str, entry: dict, *, ttl_seconds: int) -> None:
        now = utcnow()
        expires_at = now + timedelta(seconds=max(60, int(ttl_seconds)))
        values = {
            "cache_key": cache_key,
            "normalized_query": entry["normalized_query"],
            "collection": entry["collection"],
            "fingerprint": entry["fingerprint"],
            "model": entry["model"],
            "answer": entry["answer"],
            "citations": entry["citations"],
            "context_chunk_ids": entry["context_chunk_ids"],
            "hit_count": 0,
            "created_at": now,
            "expires_at": expires_at,
        }
        async with async_session() as db:
            dialect = db.bind.dialect.name if db.bind is not None else ""
            insert_fn = pg_insert if dialect == "postgresql" else sqlite_insert
            stmt = insert_fn(ProtocolQaCache).values(**values).on_conflict_do_update(
                index_elements=[ProtocolQaCache.cache_key],
                set_={k: v for k, v in values.items() if k != "cache_key"},
            )
            await db.execute(stmt)
            await db.commit()

    async def prune_expired(self, *, limit: int = 200) -> int:
        now = utcnow()
        async with async_session() as db:
            keys = (
                await db.scalars(
                    select(ProtocolQaCache.cache_key)
                    .where(ProtocolQaCache.expires_at <= now)
                    .order_by(ProtocolQaCache.expires_at)
                    .limit(limit)
                )
            ).all()
            if not keys:
                return 0
            result = await db.execute(
                delete(ProtocolQaCache).where(
                    ProtocolQaCache.cache_key.in_(keys),
                    ProtocolQaCache.expires_at <= now,
                )
            )
            await db.commit()
            return int(result.rowcount or 0)


_custom_store: ProtocolCacheStore | None = None
_db_store = DbProtocolCacheStore()


def set_protocol_cache_store(store: ProtocolCacheStore | None) -> None:
    """Register a custom cache backend (e.g., Redis adapter or test double)."""
    global _custom_store
    _custom_store = store


def get_protocol_cache_store() -> ProtocolCacheStore:
    if _custom_store is not None:
        return _custom_store
    backend = (settings.protocol_qa_cache_backend or "db").strip().lower()
    if backend == "db":
        return _db_store
    raise RuntimeError(f"Unsupported protocol QA cache backend: {backend!r}")


async def prune_expired_protocol_cache(*, limit: int = 200) -> int:
    """Best-effort cleanup of expired DB cache rows."""
    store = get_protocol_cache_store()
    prune = getattr(store, "prune_expired", None)
    if prune is None:
        return 0
    try:
        return await prune(limit=limit)
    except Exception as error:
        logger.warning("Protocol QA cache prune skipped (%s)", type(error).__name__)
        return 0


async def lookup_protocol_cache(cache_key: str) -> dict | None:
    """Best-effort cache lookup; returns None on miss or backend error."""
    if not settings.protocol_qa_cache_enabled or not cache_key:
        return None
    try:
        return await get_protocol_cache_store().get(cache_key)
    except Exception as error:
        logger.warning("Protocol QA cache lookup skipped (%s)", type(error).__name__)
        return None


async def save_protocol_cache(
    cache_key: str,
    *,
    query: str,
    indexed: dict,
    model: str,
    answer: str,
    citations: list[dict],
    context_chunk_ids: list[str],
) -> bool:
    """Best-effort cache write; only persists non-empty, citation-grounded answers."""
    if not settings.protocol_qa_cache_enabled or not cache_key:
        return False
    if not answer or len(answer.strip()) < 20 or not citations:
        return False
    metadata = indexed.get("index_metadata") or {}
    entry = {
        "normalized_query": normalize_cache_query(query),
        "collection": indexed.get("collection") or "",
        "fingerprint": metadata.get("fingerprint") or "",
        "model": model or "",
        "answer": answer,
        "citations": citations,
        "context_chunk_ids": list(context_chunk_ids or []),
    }
    try:
        await get_protocol_cache_store().set(
            cache_key, entry, ttl_seconds=settings.protocol_qa_cache_ttl_seconds
        )
        return True
    except Exception as error:
        logger.warning("Protocol QA cache write skipped (%s)", type(error).__name__)
        return False
