"""Unit tests for sub-query decomposition and multi-query recall merge."""

import asyncio
from unittest.mock import AsyncMock

import numpy as np
from pydantic import SecretStr

from app.config import settings
from app.services import protocol_decompose as decomp
from app.services.protocol_retrieval import _merge_rankings


def test_should_decompose_query_gate():
    # Single-topic / short queries skipped
    assert not decomp.should_decompose_query("5G 计费架构")
    assert not decomp.should_decompose_query("Explain Npcf_SMPolicyControl_Create")
    assert not decomp.should_decompose_query("Explain TS 23.501 network slicing")

    # Pure single-spec Rel-17 vs Rel-19 comparison skipped (handled by paired comparison)
    assert not decomp.should_decompose_query(
        "Compare Rel-17 and Rel-19 of Npcf_SMPolicyControl_Create in TS 29.512"
    )

    # Multi-spec / compound multi-aspect queries trigger
    assert decomp.should_decompose_query(
        "Npcf_SMPolicyControl_Create 在 PDU 会话建立的哪个阶段触发，以及 HTTP 方法和路径是什么"
    )
    assert decomp.should_decompose_query(
        "When is Npcf_SMPolicyControl_Create triggered in TS 23.502 and what is its HTTP path in TS 29.512?"
    )
    assert decomp.should_decompose_query(
        "比较 5G 在线计费和离线计费的区别"
    )


def test_parse_sub_queries_hard_constraints():
    raw = '{"sub_queries": ["PDU session establishment Npcf_SMPolicyControl_Create trigger TS 23.502", "Npcf_SMPolicyControl_Create HTTP method path 201 response TS 29.512"]}'
    parsed = decomp.parse_sub_queries(raw, "Compare TS 23.502 trigger and TS 29.512 HTTP path")
    assert parsed == [
        "PDU session establishment Npcf_SMPolicyControl_Create trigger TS 23.502",
        "Npcf_SMPolicyControl_Create HTTP method path 201 response TS 29.512",
    ]
    # Unmentioned spec/release tags hallucinated by LLM are stripped by code
    stripped = decomp.parse_sub_queries(
        '{"sub_queries": ["Npcf_SMPolicyControl_Create trigger 3GPP TS 23.502 Release 17", "Npcf_SMPolicyControl_Create HTTP path TS 29.512 Rel-17"]}',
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

    # Error falls back safely to []
    monkeypatch.setattr(decomp.openclaw, "chat", AsyncMock(side_effect=RuntimeError("timeout")))
    assert asyncio.run(
        decomp.decompose_protocol_query("TS 23.502 trigger and TS 29.512 HTTP path?")
    ) == []


def test_merge_rankings_combines_main_and_sub_queries():
    main_rank = [("c_main", 0.9), ("c_shared", 0.8)]
    sub1_rank = [("c_sub1", 0.95), ("c_shared", 0.85)]
    sub2_rank = [("c_sub2", 0.92)]
    merged = _merge_rankings([main_rank, sub1_rank, sub2_rank], limit=4)
    ids = [cid for cid, _ in merged]
    assert set(ids) == {"c_main", "c_shared", "c_sub1", "c_sub2"}
    assert ids[0] == "c_shared"
