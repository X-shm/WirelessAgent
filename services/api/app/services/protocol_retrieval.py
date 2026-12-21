"""Hybrid retrieval and cloud reranking for the 3GPP protocol collection."""

from array import array
from collections import Counter
from functools import partial
import math
import re

import httpx
import numpy as np
from anyio.to_thread import run_sync

from .protocol_index import DIMENSION, MODEL, dense_protocol_search, embed_protocol_queries, embed_protocol_query
from .protocol_router import apply_intent_preference
from .protocol_scope import ProtocolScopeUnavailable, mentioned_protocol_specs, requested_protocol_scope


DENSE_TOP_K = 50
BM25_TOP_K = 50
RRF_K = 60
RRF_TOP_K = 25
RRF_WEIGHTS = {"dense": 1.0, "bm25": 1.0}
CONTEXT_TOP_K = 5
PREFERRED_SPEC_SLOTS = 4
COMPARISON_MAX_CLAUSES = 3
COMPARISON_MAX_EVIDENCE = 8
OVERVIEW_CANDIDATES = 4
BM25_PARAMETERS = {"k1": 1.5, "b": 0.75, "epsilon": 0.25}
RERANK_MODEL = "qwen3.7-text-rerank"
RERANK_URL = "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"
TOKEN = re.compile(r"[^\W_]+(?:[./_-][^\W_]+)*")
_CHUNK_SEQ = re.compile(r":(\d+)(?::step-\d+-\d+)?$")
_CLAUSE_REF = re.compile(r"\b\d+\.\d+")
_API_NAME = re.compile(r"\bN[a-z]{2,5}_[A-Za-z0-9_]+")
_REFERENCES_QUERY = re.compile(r"(?:\breferences?\b|\bclause\s*2\b|参考文献|第\s*2\s*章)", re.I)
_OVERVIEW_QUERY = re.compile(
    r"(?:\b(?:how\s+does|how\s+do|what\s+is|what\s+are|explain|overview|describe)\b|如何|怎么(?:工作|实现)|什么是|原理|概述|介绍|检索|查(?:一下|下)|了解)",
    re.I,
)
_ZH_3GPP_TERMS = (
    ("计费", "charging CHF Nchf CDR"),
    ("网络切片", "network slicing S-NSSAI NSSAI"),
    ("切片", "network slicing S-NSSAI"),
    ("会话建立", "PDU session establishment"),
    ("会话管理", "session management SMF"),
    ("注册", "registration AMF"),
    ("切换", "handover mobility"),
    ("漫游", "roaming LBO home routed"),
    ("策略控制", "policy control PCF PCC"),
    ("策略", "policy PCF PCC"),
    ("鉴权", "authentication AUSF"),
    ("认证", "authentication security"),
    ("安全", "security integrity ciphering"),
    ("架构", "architecture framework"),
    ("流程", "procedure"),
    ("服务质量", "QoS 5QI"),
)


def _chunk_seq_num(chunk_id):
    match = _CHUNK_SEQ.search(chunk_id)
    return int(match[1]) if match else 10**9


def _is_heading_only(text, metadata):
    section_path = metadata.get("section_path") or ""
    if not section_path:
        return False
    compact = " ".join((text or "").split()).lower()
    if not compact or len(compact) > 160:
        return False
    leaf = " ".join(section_path.split(">")[-1].split()).lower()
    return bool(leaf) and (compact == leaf or (len(compact) <= len(leaf) + 12 and leaf in compact))


def _lexical_query(query):
    extras = [terms for zh, terms in _ZH_3GPP_TERMS if zh in query]
    return f"{query} {' '.join(extras)}" if extras else query


def retrieval_parameters(document_id=None):
    return {
        "embedding_model": MODEL, "rerank_model": RERANK_MODEL,
        "dense_top_k": DENSE_TOP_K, "bm25_top_k": BM25_TOP_K, "bm25": dict(BM25_PARAMETERS),
        "rrf_k": RRF_K, "rrf_top_k": RRF_TOP_K, "rrf_weights": dict(RRF_WEIGHTS), "context_top_k": CONTEXT_TOP_K,
        "preferred_spec_slots": PREFERRED_SPEC_SLOTS,
        "comparison_max_clauses": COMPARISON_MAX_CLAUSES, "comparison_max_evidence": COMPARISON_MAX_EVIDENCE,
        "overview_candidates": OVERVIEW_CANDIDATES,
        "document_id": document_id,
    }


def _rank(scored_chunks, limit=None):
    return sorted(scored_chunks, key=lambda item: (-item[1], item[0]))[:limit]


def _merge_rankings(rankings, limit, *, main_weight=1.0, sub_weight=0.7):
    fused = {}
    for idx, ranking in enumerate(rankings):
        weight = main_weight if idx == 0 else sub_weight
        for rank, (chunk_id, _) in enumerate(ranking, 1):
            fused[chunk_id] = fused.get(chunk_id, 0.0) + weight / (RRF_K + rank)
    return _rank(fused.items(), limit)


def _trace(ranking):
    return [
        {"chunk_id": chunk_id, "rank": rank, "score": score}
        for rank, (chunk_id, score) in enumerate(ranking, 1)
    ]


def _search_text(text, metadata):
    section_path = metadata.get("section_path")
    return f"{section_path}\n{text}" if section_path else text


class ProtocolRerankError(ValueError):
    def __init__(self, result: dict):
        super().__init__("Protocol candidate reranking failed")
        self.result = result


async def _run_once(_name, operation, *, remote=False):
    return await operation()


class _InvertedBM25Okapi:
    """Memory-compact inverted-index BM25Okapi matching rank_bm25.BM25Okapi scoring."""

    def __init__(self, corpus, *, k1: float = 1.5, b: float = 0.75, epsilon: float = 0.25):
        self.k1 = k1
        self.b = b
        self.epsilon = epsilon
        postings_docs: dict[str, array] = {}
        postings_tfs: dict[str, array] = {}
        doc_lens = array("I")

        for doc_id, tokens in enumerate(corpus):
            doc_lens.append(len(tokens))
            if not tokens:
                continue
            freqs = Counter(tokens)
            for term, tf in freqs.items():
                docs_arr = postings_docs.get(term)
                if docs_arr is None:
                    postings_docs[term] = array("I", (doc_id,))
                    postings_tfs[term] = array("I", (tf,))
                else:
                    docs_arr.append(doc_id)
                    postings_tfs[term].append(tf)

        self.corpus_size = len(doc_lens)
        self.avgdl = (sum(doc_lens) / self.corpus_size) if self.corpus_size else 0.0
        self.postings: dict[str, tuple[array, array]] = {
            term: (postings_docs[term], postings_tfs[term]) for term in postings_docs
        }

        idf: dict[str, float] = {}
        idf_sum = 0.0
        negative_terms = []
        n = self.corpus_size
        for term, (docs_arr, _) in self.postings.items():
            df = len(docs_arr)
            val = math.log(n - df + 0.5) - math.log(df + 0.5)
            idf[term] = val
            idf_sum += val
            if val < 0:
                negative_terms.append(term)
        avg_idf = (idf_sum / len(idf)) if idf else 0.0
        eps = epsilon * avg_idf
        for term in negative_terms:
            idf[term] = eps
        self.idf = idf

        if self.avgdl > 0:
            inv_avgdl = b / self.avgdl
            one_minus_b = 1.0 - b
            self.doc_norm = array("d", (k1 * (one_minus_b + dl * inv_avgdl) for dl in doc_lens))
        else:
            self.doc_norm = array("d", (k1 * (1.0 - b) for _ in doc_lens))

    def score_top(
        self,
        tokens: list[str],
        chunk_ids: list[str],
        limit: int,
        *,
        allowed_positions: set[int] | None = None,
        positive_only: bool = False,
        excluded_chunk_ids: set[str] | None = None,
    ) -> list[tuple[str, float]]:
        scores: dict[int, float] = {}
        k1_plus_1 = self.k1 + 1.0
        doc_norm = self.doc_norm
        postings = self.postings
        idf_map = self.idf

        for term in tokens:
            entry = postings.get(term)
            if entry is None:
                continue
            term_idf = idf_map[term]
            docs_arr, tfs_arr = entry
            if allowed_positions is None:
                for doc_id, tf in zip(docs_arr, tfs_arr):
                    scores[doc_id] = scores.get(doc_id, 0.0) + term_idf * (tf * k1_plus_1) / (tf + doc_norm[doc_id])
            else:
                for doc_id, tf in zip(docs_arr, tfs_arr):
                    if doc_id in allowed_positions:
                        scores[doc_id] = scores.get(doc_id, 0.0) + term_idf * (tf * k1_plus_1) / (tf + doc_norm[doc_id])

        ranked_items = (
            (chunk_ids[doc_id], score)
            for doc_id, score in scores.items()
            if (not positive_only or score > 0)
            and (excluded_chunk_ids is None or chunk_ids[doc_id] not in excluded_chunk_ids)
        )
        top = _rank(ranked_items, limit)
        if positive_only or len(top) >= limit:
            return top

        seen_docs = set(scores)
        candidate_positions = allowed_positions if allowed_positions is not None else range(self.corpus_size)
        zero_chunks = sorted(
            chunk_ids[pos]
            for pos in candidate_positions
            if pos not in seen_docs and (excluded_chunk_ids is None or chunk_ids[pos] not in excluded_chunk_ids)
        )
        need = limit - len(top)
        return _rank([*top, *((cid, 0.0) for cid in zero_chunks[:need])], limit)


class ProtocolRetriever:
    """Build BM25 once from the same published Chroma collection used for dense search."""

    def __init__(self, collection):
        count = collection.count()
        if not count:
            raise ValueError("The protocol collection is empty")
        self.collection = collection
        self.chunk_ids = []
        self.document_ids = []
        self.doc_positions: dict[str, set[int]] = {}
        self.chunk_documents = {}
        self.chunk_clauses = {}
        self.chunk_pages = {}
        self.chunk_content_types = {}
        self.heading_only_chunks = set()
        self.architecture_positions = []
        self.clause_chunks = {}
        self.document_metadata = {}

        def corpus_tokens():
            for offset in range(0, count, 512):
                batch = collection.get(limit=512, offset=offset, include=["documents", "metadatas"])
                for chunk_id, text, metadata in zip(batch["ids"], batch["documents"], batch["metadatas"], strict=True):
                    position = len(self.chunk_ids)
                    self.chunk_ids.append(chunk_id)
                    document_id = metadata["document_id"]
                    self.document_ids.append(document_id)
                    self.doc_positions.setdefault(document_id, set()).add(position)
                    self.chunk_documents[chunk_id] = document_id
                    if _is_heading_only(text, metadata):
                        self.heading_only_chunks.add(chunk_id)
                    content_type = metadata.get("content_type")
                    if content_type:
                        self.chunk_content_types[chunk_id] = content_type
                        if content_type == "architecture":
                            self.architecture_positions.append(position)
                    clause = metadata.get("clause")
                    page_start = metadata.get("pdf_page_start")
                    page_end = metadata.get("pdf_page_end", page_start)
                    if clause is not None:
                        clause_str = str(clause)
                        self.chunk_clauses[chunk_id] = clause_str
                        self.clause_chunks.setdefault((document_id, clause_str), []).append(
                            (page_start if isinstance(page_start, int) else 0, _chunk_seq_num(chunk_id), chunk_id)
                        )
                    if isinstance(page_start, int):
                        self.chunk_pages[chunk_id] = (page_start, page_end if isinstance(page_end, int) else page_start)
                    if document_id not in self.document_metadata:
                        self.document_metadata[document_id] = (
                            metadata.get("spec"), str(metadata.get("release")), metadata.get("version"),
                        )
                    yield TOKEN.findall(_search_text(text, metadata).lower())

        self.bm25 = _InvertedBM25Okapi(corpus_tokens(), **BM25_PARAMETERS)
        self.architecture_position_set = set(self.architecture_positions)
        if len(self.chunk_ids) != count or len(set(self.chunk_ids)) != count:
            raise ValueError("Protocol collection changed while loading BM25")
        for key, items in self.clause_chunks.items():
            items.sort()
            self.clause_chunks[key] = [chunk_id for _, _, chunk_id in items]

    def _available_versions(self, spec, available):
        versions = set()
        for doc_id in available:
            doc_spec, release, version = self.document_metadata[doc_id]
            if doc_spec != spec:
                continue
            parts = []
            if release not in (None, "", "None"):
                parts.append(f"Rel-{release}")
            if version:
                parts.append(f"v{version}")
            versions.add(" ".join(parts) or doc_id)
        return sorted(versions)

    async def _scope(self, requested, document_id):
        available = set(self.document_metadata)
        if document_id:
            available.intersection_update([document_id])
        allowed_ids = set()
        excluded_ids = set()
        missing = []
        available_versions = {}
        for selector in requested:
            matches = {
                candidate_id for candidate_id, (spec, release, version) in self.document_metadata.items()
                if candidate_id in available
                and (selector["spec"] is None or spec == selector["spec"])
                and (selector["release"] is None or release == str(selector["release"]))
                and (selector["version"] is None or version == selector["version"])
            }
            if selector.get("exclude"):
                excluded_ids.update(matches)
                continue
            if not matches:
                missing.append(selector)
                if selector.get("spec") and selector["spec"] not in available_versions:
                    available_versions[selector["spec"]] = self._available_versions(selector["spec"], available)
            allowed_ids.update(matches)
        if all(selector.get("exclude") for selector in requested):
            allowed_ids = available
        result = {"requested": requested, "document_ids": sorted(allowed_ids - excluded_ids), "missing": missing}
        if available_versions:
            result["available_versions"] = available_versions
        return result

    def _dense(self, vector, document_ids):
        hits = dense_protocol_search(self.collection, vector, top_k=DENSE_TOP_K, document_ids=document_ids, include_content=False)
        return _rank((hit["chunk_id"], 1.0 - hit["distance"]) for hit in hits)

    def _dense_multi(self, vectors, document_ids):
        rankings = [self._dense(vector, document_ids) for vector in vectors]
        return _merge_rankings(rankings, DENSE_TOP_K)

    def _allowed_positions(self, document_ids):
        positions = set()
        for doc_id in document_ids:
            positions.update(self.doc_positions.get(doc_id, ()))
        return positions

    def _lexical(self, query, document_ids, *, positive_only=False):
        tokens = TOKEN.findall(_lexical_query(query).lower())
        allowed = self._allowed_positions(document_ids) if document_ids else None
        return self.bm25.score_top(
            tokens, self.chunk_ids, BM25_TOP_K, allowed_positions=allowed, positive_only=positive_only,
        )

    def _lexical_multi(self, queries, document_ids):
        rankings = [self._lexical(q, document_ids, positive_only=True) for q in queries]
        return _merge_rankings(rankings, BM25_TOP_K)

    def _is_broad_overview_query(self, query, requested, preferred_specs):
        return (
            not requested
            and not preferred_specs
            and not _CLAUSE_REF.search(query)
            and not _API_NAME.search(query)
            and bool(_OVERVIEW_QUERY.search(query))
        )

    def _architecture_lexical(self, query, document_ids):
        if not self.architecture_position_set:
            return []
        if document_ids:
            positions = self.architecture_position_set & self._allowed_positions(document_ids)
        else:
            positions = self.architecture_position_set
        if not positions:
            return []
        tokens = TOKEN.findall(f"{_lexical_query(query)} architecture overview framework".lower())
        return self.bm25.score_top(
            tokens,
            self.chunk_ids,
            OVERVIEW_CANDIDATES,
            allowed_positions=positions,
            positive_only=True,
            excluded_chunk_ids=self.heading_only_chunks,
        )

    def _merge_overview_candidates(self, fused, overview):
        if not overview:
            return fused
        existing = {chunk_id for chunk_id, _ in fused}
        additions = [item for item in overview if item[0] not in existing]
        if not additions:
            return fused
        keep = max(0, RRF_TOP_K - len(additions))
        base = fused[:keep]
        base_score = base[-1][1] if base else 0.0
        injected = [(chunk_id, base_score) for chunk_id, _ in additions]
        return (base + injected)[:RRF_TOP_K]

    async def _fuse(self, dense, bm25):
        fused_scores = {}
        for name, ranking in (("dense", dense), ("bm25", bm25)):
            for rank, (chunk_id, _) in enumerate(ranking, 1):
                fused_scores[chunk_id] = fused_scores.get(chunk_id, 0.0) + RRF_WEIGHTS[name] / (RRF_K + rank)
        return _rank(fused_scores.items(), RRF_TOP_K)

    def _passages(self, ids, document_ids):
        if not ids:
            return {}
        rows = self.collection.get(ids=ids, include=["documents", "metadatas"])
        passages = {
            chunk_id: {"chunk_id": chunk_id, "text": text, "metadata": metadata}
            for chunk_id, text, metadata in zip(rows["ids"], rows["documents"], rows["metadatas"], strict=True)
        }
        if set(passages) != set(ids) or len(rows["ids"]) != len(ids):
            raise ValueError("Ranked protocol passages are missing or duplicated")
        if document_ids and any(row["metadata"]["document_id"] not in document_ids for row in passages.values()):
            raise ValueError("Ranked protocol passages are outside the requested document scope")
        return passages

    def _next_page_continuation(self, doc_id, clause, chunk_id):
        ordered = self.clause_chunks.get((doc_id, clause)) or []
        pages = self.chunk_pages.get(chunk_id)
        if not pages or chunk_id not in ordered:
            return None
        position = ordered.index(chunk_id)
        if position + 1 >= len(ordered):
            return None
        neighbor = ordered[position + 1]
        neighbor_pages = self.chunk_pages.get(neighbor)
        if neighbor_pages and neighbor_pages[0] == pages[1] + 1:
            return neighbor
        return None

    def _select_comparison_evidence(self, reranked, document_ids):
        if len(document_ids) < 2:
            return None
        specs = {self.document_metadata.get(doc_id, (None,))[0] for doc_id in document_ids}
        if len(specs) != 1 or None in specs:
            return None
        best_in_rerank = {}
        clause_order = []
        for chunk_id, _ in reranked:
            doc_id = self.chunk_documents.get(chunk_id)
            clause = self.chunk_clauses.get(chunk_id)
            if not doc_id or not clause:
                continue
            best_in_rerank.setdefault((doc_id, clause), chunk_id)
            if clause not in clause_order:
                clause_order.append(clause)
        if not clause_order:
            return None

        selected = []
        seen = set()
        for clause_index, clause in enumerate(clause_order[:COMPARISON_MAX_CLAUSES]):
            group = []
            for doc_id in document_ids:
                cid = best_in_rerank.get((doc_id, clause))
                if cid is None:
                    candidates = self.clause_chunks.get((doc_id, clause))
                    cid = candidates[0] if candidates else None
                if cid and cid not in seen and cid not in group:
                    group.append(cid)
                    if clause_index == 0:
                        continuation = self._next_page_continuation(doc_id, clause, cid)
                        if continuation and continuation not in seen and continuation not in group:
                            group.append(continuation)
            if not group or len(selected) + len(group) > COMPARISON_MAX_EVIDENCE:
                continue
            selected.extend(group)
            seen.update(group)
        return selected or None

    def _preceding_opening_chunk(self, chunk_id):
        if self.chunk_content_types.get(chunk_id) == "definition":
            return None
        doc_id = self.chunk_documents.get(chunk_id)
        clause = self.chunk_clauses.get(chunk_id)
        if not doc_id or not clause:
            return None
        ordered = self.clause_chunks.get((doc_id, clause)) or []
        if len(ordered) < 2 or ordered[1] != chunk_id:
            return None
        prev_id = ordered[0]
        cur_pages = self.chunk_pages.get(chunk_id)
        prev_pages = self.chunk_pages.get(prev_id)
        if cur_pages and prev_pages and prev_pages[1] < cur_pages[0] - 1:
            return None
        return prev_id

    def _expand_heading_chunk(self, chunk_id):
        if chunk_id not in self.heading_only_chunks:
            return chunk_id
        doc_id = self.chunk_documents.get(chunk_id)
        clause = self.chunk_clauses.get(chunk_id)
        if not doc_id or not clause:
            return None
        ordered = self.clause_chunks.get((doc_id, clause)) or []
        if chunk_id not in ordered:
            return None
        for neighbor in ordered[ordered.index(chunk_id) + 1:]:
            if neighbor not in self.heading_only_chunks:
                return neighbor
        return None

    def _select_evidence(self, reranked, preferred_specs, document_ids=(), limit=CONTEXT_TOP_K, *, allow_references=False):
        paired = self._select_comparison_evidence(reranked, document_ids)
        if paired:
            return paired
        expanded = []
        seen = set()
        for chunk_id, score in reranked:
            resolved = self._expand_heading_chunk(chunk_id)
            if resolved and resolved not in seen:
                expanded.append((resolved, score))
                seen.add(resolved)
        pool = expanded if len(expanded) >= min(limit, len(reranked)) else reranked
        if not allow_references:
            non_ref = [item for item in pool if self.chunk_clauses.get(item[0]) != "2"]
            ref = [item for item in pool if self.chunk_clauses.get(item[0]) == "2"]
            if non_ref:
                pool = non_ref + ref
        if not preferred_specs:
            selected = [chunk_id for chunk_id, _ in pool[:limit]]
        else:
            preferred = set(preferred_specs)
            primary_limit = min(PREFERRED_SPEC_SLOTS, max(1, limit - 1)) if limit > 1 else limit
            primary = []
            other = []
            for chunk_id, _ in pool:
                doc_id = self.chunk_documents.get(chunk_id)
                spec = self.document_metadata.get(doc_id, (None,))[0] if doc_id else None
                if spec in preferred and len(primary) < primary_limit:
                    primary.append(chunk_id)
                else:
                    other.append(chunk_id)
            selected = (primary + other)[:limit]
        if selected:
            opening = self._preceding_opening_chunk(selected[0])
            if opening and opening not in selected and opening not in self.heading_only_chunks:
                selected = [opening, *selected][:limit]
        return selected

    async def search(self, query: str, http: httpx.AsyncClient, api_key: str, *, document_id: str | None = None,
                     scope_query: str | None = None, intent: dict | None = None,
                     sub_queries: list[str] | None = None, step=_run_once) -> dict:
        scope_source = scope_query or query
        requested = requested_protocol_scope(scope_source)
        has_positive_scope = any(not selector.get("exclude") for selector in requested)
        preferred_specs = [] if (has_positive_scope or document_id) else mentioned_protocol_specs(scope_source)
        document_ids = (document_id,) if document_id else ()
        if requested:
            scope = await step("scope", partial(self._scope, requested, document_id))
            if scope["missing"] or not scope["document_ids"]:
                raise ProtocolScopeUnavailable()
            document_ids = tuple(scope["document_ids"])
        elif preferred_specs:
            indexed_specs = {meta[0] for meta in self.document_metadata.values() if meta[0]}
            missing_specs = [
                {"spec": spec, "release": None, "version": None}
                for spec in preferred_specs
                if indexed_specs and spec not in indexed_specs
            ]
            if missing_specs:
                async def _missing_spec_scope():
                    return {
                        "requested": missing_specs,
                        "document_ids": [],
                        "missing": missing_specs,
                        "available_versions": {item["spec"]: [] for item in missing_specs},
                    }
                await step("scope", _missing_spec_scope)
                raise ProtocolScopeUnavailable()
        extra_queries = [
            q.strip() for q in (sub_queries or [])
            if isinstance(q, str) and q.strip() and q.strip().lower() != query.strip().lower()
        ][:3]
        if extra_queries:
            all_queries = [query, *extra_queries]
            raw_vectors = await step("embedding", partial(embed_protocol_queries, all_queries, http, api_key), remote=True)
            arr = np.asarray(raw_vectors, dtype=np.float32)
            if arr.size != len(all_queries) * DIMENSION:
                raise ValueError("Embedding checkpoint shape does not match decomposed query count")
            vectors = arr.reshape(len(all_queries), DIMENSION)
            dense = await step("dense", partial(run_sync, self._dense_multi, vectors, document_ids))
            bm25 = await step("bm25", partial(run_sync, self._lexical_multi, all_queries, document_ids))
        else:
            vector = await step("embedding", partial(embed_protocol_query, query, http, api_key), remote=True)
            if np.asarray(vector, dtype=np.float32).shape != (DIMENSION,):
                raise ValueError("Embedding checkpoint shape does not match single query dimension")
            dense = await step("dense", partial(run_sync, self._dense, vector, document_ids))
            bm25 = await step("bm25", partial(run_sync, self._lexical, query, document_ids))

        async def fuse_candidates():
            fused_rows = await self._fuse(dense, bm25)
            if self._is_broad_overview_query(query, requested, preferred_specs):
                overview = await run_sync(self._architecture_lexical, query, document_ids)
                fused_rows = self._merge_overview_candidates(fused_rows, overview)
            return fused_rows

        fused = await step("rrf", fuse_candidates)
        result = {
            "query": query,
            "index_metadata": dict(self.collection.metadata or {}),
            "parameters": retrieval_parameters(document_id or None),
            "trace": {
                "dense": _trace(dense), "bm25": _trace(bm25), "rrf": _trace(fused), "rerank": [],
            },
            "evidence": [],
        }
        if not fused:
            return result

        async def rerank():
            ids = [chunk_id for chunk_id, _ in fused]
            passages = await run_sync(self._passages, ids, document_ids)
            documents = [_search_text(passages[chunk_id]["text"], passages[chunk_id]["metadata"]) for chunk_id in ids]
            try:
                return await self._rerank(query, ids, documents, http, api_key)
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                raise ProtocolRerankError(result) from exc

        reranked = await step("rerank", rerank, remote=True)
        result["trace"]["rerank"] = _trace(reranked)
        ranked_for_selection = apply_intent_preference(reranked, intent, self.chunk_content_types) if intent else reranked
        allow_references = bool(_REFERENCES_QUERY.search(scope_source) or _REFERENCES_QUERY.search(query))
        ids = self._select_evidence(ranked_for_selection, preferred_specs, document_ids, allow_references=allow_references)
        passages = await step("evidence", partial(run_sync, self._passages, ids, document_ids))
        result["evidence"] = [passages[chunk_id] for chunk_id in ids]
        if preferred_specs:
            result["preferred_specs"] = preferred_specs
        if intent and intent.get("intent") not in (None, "general"):
            result["intent"] = intent["intent"]
        if extra_queries:
            result["sub_queries"] = extra_queries
        return result

    async def _rerank(self, query, ids, documents, http: httpx.AsyncClient, api_key):
        response = await http.post(
            RERANK_URL,
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "model": RERANK_MODEL,
                "input": {"query": query, "documents": documents},
                "parameters": {"top_n": len(ids), "return_documents": False},
            },
            timeout=30,
        )
        response.raise_for_status()
        scores = {}
        for row in response.json()["output"]["results"]:
            position, score = row["index"], row["relevance_score"]
            if type(position) is not int or not 0 <= position < len(ids) or position in scores:
                raise ValueError("Qwen rerank returned an invalid or duplicate candidate index")
            if type(score) not in (int, float) or not 0 <= score <= 1:
                raise ValueError("Qwen rerank returned an invalid relevance score")
            scores[position] = score
        if len(scores) != len(ids):
            raise ValueError("Qwen rerank returned incomplete candidate scores")
        return _rank((ids[position], score) for position, score in scores.items())
