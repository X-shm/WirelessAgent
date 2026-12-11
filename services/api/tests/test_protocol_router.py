import asyncio
from unittest.mock import AsyncMock

from app.services import protocol_router as router


def test_should_route_intent_skips_exact_subclause_queries():
    assert router.should_route_intent("How does charging work in 5G?") is True
    assert router.should_route_intent("Explain clause 4.2.2.16 of TS 29.512.") is False


def test_parse_intent_response_enforces_allowlist():
    assert router.parse_intent_response('{"intent":"architecture"}') == {
        "intent": "architecture",
        "preferred_content_types": ["architecture"],
    }
    assert router.parse_intent_response('{"intent":"unknown_type"}') == {
        "intent": "general",
        "preferred_content_types": [],
    }
    assert router.parse_intent_response("not json") == {
        "intent": "general",
        "preferred_content_types": [],
    }


def test_apply_intent_preference_boosts_matching_content_types_boundedly():
    reranked = [("c_prose", 0.82), ("c_arch", 0.80), ("c_low", 0.50)]
    types = {"c_prose": "prose", "c_arch": "architecture", "c_low": "architecture"}
    routed = router.apply_intent_preference(
        reranked,
        {"intent": "architecture", "preferred_content_types": ["architecture"]},
        types,
    )
    # c_arch (0.80 + 0.04 = 0.84) overtakes close c_prose (0.82), while c_low (0.54) stays last.
    assert [cid for cid, _ in routed] == ["c_arch", "c_prose", "c_low"]


def test_classify_protocol_intent_falls_back_on_error(monkeypatch):
    async def fake_chat(messages, **kwargs):
        return {"choices": [{"message": {"content": '{"intent":"procedure"}'}}]}

    monkeypatch.setattr(router.openclaw, "chat", fake_chat)

    async def verify():
        res = await router.classify_protocol_intent("Explain PDU session establishment.")
        assert res["intent"] == "procedure"
        assert "procedure_step" in res["preferred_content_types"]

        monkeypatch.setattr(router.openclaw, "chat", AsyncMock(side_effect=RuntimeError("boom")))
        fallback = await router.classify_protocol_intent("Explain PDU session establishment.")
        assert fallback == {"intent": "general", "preferred_content_types": []}

    asyncio.run(verify())
