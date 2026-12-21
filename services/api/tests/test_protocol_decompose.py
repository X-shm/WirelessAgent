"""Unit tests for sub-query decomposition, batch embedding, and multi-query recall merge."""

import asyncio
from unittest.mock import AsyncMock

import httpx
import numpy as np
import pytest
from pydantic import SecretStr

from app.config import settings
from app.services import protocol_decompose as decomp
from app.services.protocol_index import DIMENSION, MODEL, embed_protocol_queries
from app.services.protocol_retrieval import BM25_PARAMETERS, _InvertedBM25Okapi, _merge_rankings


def test_should_decompose_query_gate():
    # Single-topic / short queries skipped
    assert not decomp.should_decompose_query("5G 计费架构")
    assert not decomp.should_decompose_query("Explain Npcf_SMPolicyControl_Create")
    assert not decomp.should_decompose_query("Explain TS 23.501 network slicing")

    # Pure single-spec Rel-17 vs Rel-19 comparison skipped (English & CJK-adjacent)
    assert not decomp.should_decompose_query(
        "Compare Rel-17 and Rel-19 of Npcf_SMPolicyControl_Create in TS 29.512"
    )
    assert not decomp.should_decompose_query(
        "比较TS 29.512的Rel-17和Rel-19差异"
    )

    # Multi-spec (including CJK-adjacent without spaces) & 3-level clause comparison trigger
    assert decomp.should_decompose_query("对比TS 23.502和TS 29.512")
    assert decomp.should_decompose_query("Compare clause 15.2.1 and 15.2.2 in TS 23.501")
    assert decomp.should_decompose_query(
        "Npcf_SMPolicyControl_Create 在 PDU 会话建立的哪个阶段触发，以及 HTTP 方法和路径是什么"
    )
    assert decomp.should_decompose_query(
        "When is Npcf_SMPolicyControl_Create triggered in TS 23.502 and what is its HTTP path in TS 29.512?"
    )
    assert decomp.should_decompose_query("比较 5G 在线计费和离线计费的区别")


def test_parse_sub_queries_hard_constraints_and_cjk_refs():
    # CJK-adjacent TS / Release / version refs mentioned by user are preserved
    cjk_orig = "TS 23.502中的触发时机以及TS 29.512的v17.6.0接口路径"
    raw = '{"sub_queries": ["Npcf_SMPolicyControl_Create trigger TS 23.502", "Npcf_SMPolicyControl_Create HTTP path TS 29.512 v17.6.0"]}'
    assert decomp.parse_sub_queries(raw, cjk_orig) == [
        "Npcf_SMPolicyControl_Create trigger TS 23.502",
        "Npcf_SMPolicyControl_Create HTTP path TS 29.512 v17.6.0",
    ]

    # Unmentioned spec, release, and version tags hallucinated by LLM are stripped by code
    stripped = decomp.parse_sub_queries(
        '{"sub_queries": ["Npcf_SMPolicyControl_Create trigger 3GPP TS 23.502 Release 17 v17.6.0", "Npcf_SMPolicyControl_Create HTTP path TS 29.512 R19 version 19.7.0"]}',
        "Npcf_SMPolicyControl_Create 触发时机以及 HTTP 路径是什么",
    )
    assert stripped == [
        "Npcf_SMPolicyControl_Create trigger",
        "Npcf_SMPolicyControl_Create HTTP path",
    ]

    # Single sub-query returns []
    assert decomp.parse_sub_queries('{"sub_queries": ["only one query"]}') == []
    # CJK sub-queries filtered out
    assert decomp.parse_sub_queries('{"sub_queries": ["中文子查询", "English query"]}') == []
    # Capped at MAX_SUB_QUERIES = 3 and deduplicated
    many = '{"sub_queries": ["q1", "Q1", "q2", "q3", "q4"]}'
    assert decomp.parse_sub_queries(many) == ["q1", "q2", "q3"]
    # Malformed JSON returns []
    assert decomp.parse_sub_queries("not json") == []


def test_decompose_protocol_query_uses_fast_aux_and_falls_back(monkeypatch):
    monkeypatch.setattr(settings, "protocol_aux_api_key", SecretStr(""))
    monkeypatch.setattr(settings, "dashscope_api_key", SecretStr("sk-dash-decomp"))
    seen = []

    async def fake_chat(messages, **kwargs):
        seen.append((kwargs["model"], kwargs["api_key"]))
        return {
            "choices": [{
                "message": {
                    "content": '{"sub_queries": ["PDU session establishment SMF PCF trigger TS 23.502", "Npcf_SMPolicyControl_Create HTTP POST path TS 29.512"]}'
                }
            }]
        }

    monkeypatch.setattr(decomp.openclaw, "chat", fake_chat)
    res = asyncio.run(
        decomp.decompose_protocol_query(
            "Npcf_SMPolicyControl_Create 在 PDU 会话建立的哪个阶段触发，以及 HTTP 方法和路径是什么"
        )
    )
    assert len(res) == 2
    assert seen == [(settings.protocol_aux_model, "sk-dash-decomp")]

    monkeypatch.setattr(decomp.openclaw, "chat", AsyncMock(side_effect=RuntimeError("timeout")))
    assert asyncio.run(
        decomp.decompose_protocol_query("TS 23.502 trigger and TS 29.512 HTTP path?")
    ) == []


def test_embed_protocol_queries_batch_ordering_and_validation():
    vec0 = [1.0] + [0.0] * (DIMENSION - 1)
    vec1 = [0.0, 1.0] + [0.0] * (DIMENSION - 2)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": MODEL,
                "data": [
                    {"index": 1, "embedding": vec1},
                    {"index": 0, "embedding": vec0},
                ],
            },
        )

    async def run_ok():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            return await embed_protocol_queries(["q0", "q1"], http, "sk-test")

    arr = asyncio.run(run_ok())
    assert arr.shape == (2, DIMENSION)
    assert np.allclose(arr[0], vec0)
    assert np.allclose(arr[1], vec1)

    async def run_empty():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            return await embed_protocol_queries(["q0", "   "], http, "sk-test")

    with pytest.raises(ValueError, match="nonempty"):
        asyncio.run(run_empty())


def test_merge_rankings_and_positive_only_bm25_no_zero_padding():
    main_rank = [("c_main", 0.9), ("c_shared", 0.8)]
    sub1_rank = [("c_sub1", 0.95), ("c_shared", 0.85)]
    sub2_rank = [("c_sub2", 0.92)]
    merged = _merge_rankings([main_rank, sub1_rank, sub2_rank], limit=4)
    ids = [cid for cid, _ in merged]
    assert set(ids) == {"c_main", "c_shared", "c_sub1", "c_sub2"}
    assert ids[0] == "c_shared"

    bm25 = _InvertedBM25Okapi([["alpha"], ["beta"], ["gamma"]], **BM25_PARAMETERS)
    cids = ["a", "b", "c"]
    r1 = bm25.score_top(["alpha"], cids, 10, positive_only=True)
    r2 = bm25.score_top(["beta"], cids, 10, positive_only=True)
    fused = _merge_rankings([r1, r2], limit=10)
    assert {cid for cid, _ in fused} == {"a", "b"}
