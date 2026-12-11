import asyncio
from unittest.mock import AsyncMock

from app.services import protocol_sufficiency as suff


def test_needs_sufficiency_review_thresholds_and_cross_spec():
    single_spec_ev = [
        {"chunk_id": "a", "metadata": {"spec": "3GPP TS 29.512"}},
        {"chunk_id": "b", "metadata": {"spec": "3GPP TS 29.512"}},
    ]
    cross_spec_ev = [
        {"chunk_id": "a", "metadata": {"spec": "3GPP TS 29.512"}},
        {"chunk_id": "b", "metadata": {"spec": "3GPP TS 23.502"}},
    ]
    assert suff.needs_sufficiency_review([], single_spec_ev) == "insufficient"
    assert suff.needs_sufficiency_review([{"chunk_id": "a", "score": 0.10}], single_spec_ev) == "insufficient"
    assert suff.needs_sufficiency_review([{"chunk_id": "a", "score": 0.55}], single_spec_ev) == "review"
    assert suff.needs_sufficiency_review([{"chunk_id": "a", "score": 0.90}], single_spec_ev) == "sufficient"
    assert suff.needs_sufficiency_review([{"chunk_id": "a", "score": 0.90}], cross_spec_ev) == "review"
    assert suff.needs_sufficiency_review([{"chunk_id": "a", "score": 0.90}], cross_spec_ev, explicit_single_spec=True) == "sufficient"


def test_validate_judgment_rejects_out_of_scope_ids_and_handles_insufficient():
    allowed = {"c1", "c2", "c3"}
    out = suff.validate_judgment(
        '```json\n{"status":"sufficient","primary_chunk_ids":["c2","fake-id"],"supporting_chunk_ids":["c1","c2"],"gap_note":""}\n```',
        allowed,
        limit=5,
    )
    assert out["status"] == "sufficient"
    assert out["chunk_ids"] == ["c2", "c1"]

    insuff = suff.validate_judgment(
        '{"status":"insufficient","primary_chunk_ids":[],"supporting_chunk_ids":[],"gap_note":"missing"}',
        allowed,
    )
    assert insuff["status"] == "insufficient"
    assert insuff["chunk_ids"] == []

    bad = suff.validate_judgment("not json at all", allowed)
    assert bad["status"] == "fallback"
    assert bad["chunk_ids"] is None


def test_judge_protocol_evidence_calls_llm_and_falls_back_on_error(monkeypatch):
    candidates = [
        {"chunk_id": "ts29512-api", "text": "POST /sm-policies -> 201 Created", "metadata": {"spec": "3GPP TS 29.512", "clause": "A.2"}},
        {"chunk_id": "ts23502-flow", "text": "Step 7b SM Policy Association Establishment", "metadata": {"spec": "3GPP TS 23.502", "clause": "4.3.2.2.1"}},
    ]

    async def fake_chat(messages, **kwargs):
        return {"choices": [{"message": {"content": '{"status":"sufficient","primary_chunk_ids":["ts23502-flow","ts29512-api"],"supporting_chunk_ids":[],"gap_note":""}'}}]}

    monkeypatch.setattr(suff.openclaw, "chat", fake_chat)

    async def verify():
        res = await suff.judge_protocol_evidence(
            "When is Npcf_SMPolicyControl_Create triggered and what is its HTTP path?",
            candidates,
            allowed_ids={"ts29512-api", "ts23502-flow"},
        )
        assert res["status"] == "sufficient"
        assert res["chunk_ids"] == ["ts23502-flow", "ts29512-api"]

        monkeypatch.setattr(suff.openclaw, "chat", AsyncMock(side_effect=RuntimeError("timeout")))
        fallback = await suff.judge_protocol_evidence(
            "When is Npcf_SMPolicyControl_Create triggered?",
            candidates,
            allowed_ids={"ts29512-api", "ts23502-flow"},
        )
        assert fallback["status"] == "fallback"
        assert fallback["chunk_ids"] is None

    asyncio.run(verify())
