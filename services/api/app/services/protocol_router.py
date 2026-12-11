"""Lightweight LLM intent router for broad 3GPP protocol queries."""

import asyncio
import json
import re

from app.services.openclaw_client import openclaw
from app.services.protocol_aux import AUX_LLM_TIMEOUT, resolve_aux_llm


INTENT_CONTENT_TYPES = {
    "architecture": ("architecture",),
    "procedure": ("procedure_step", "procedure_context"),
    "field_definition": ("data_model", "definition", "api_resource"),
    "version_comparison": (),
    "general": (),
}
INTENT_BOOST = 0.04

_CLAUSE_REF = re.compile(r"(?<![vV\d.])\b\d+\.\d+\.\d+\b")
_JSON_BLOCK = re.compile(r"\{.*\}", re.S)
_ROUTER_PROMPT = (
    "Classify the user's 3GPP protocol question into one intent:\n"
    '- "architecture": overall system/domain architecture, functional entities, reference points\n'
    '- "procedure": step-by-step signalling call flow, trigger sequence, establishment/update/release flow\n'
    '- "field_definition": specific IE/attribute/field/API parameter/data model or terminology definition\n'
    '- "version_comparison": comparing two Releases or versions of a specification\n'
    '- "general": anything else\n'
    'Output strict JSON only: {"intent":"architecture"|"procedure"|"field_definition"|"version_comparison"|"general"}'
)


def should_route_intent(query: str) -> bool:
    """Skip LLM routing for narrow exact-subclause queries."""
    return bool(query and query.strip()) and not _CLAUSE_REF.search(query)


def parse_intent_response(raw_text: str) -> dict:
    match = _JSON_BLOCK.search(raw_text or "")
    if not match:
        return {"intent": "general", "preferred_content_types": []}
    try:
        payload = json.loads(match.group(0))
    except ValueError:
        return {"intent": "general", "preferred_content_types": []}
    intent = payload.get("intent") if isinstance(payload, dict) else None
    if intent not in INTENT_CONTENT_TYPES:
        intent = "general"
    return {"intent": intent, "preferred_content_types": list(INTENT_CONTENT_TYPES[intent])}


async def classify_protocol_intent(
    query: str,
    *,
    model: str | None = None,
    api_base_url: str | None = None,
    api_key: str | None = None,
) -> dict:
    """Classify broad protocol query intent; falls back to 'general' on any error."""
    if not should_route_intent(query):
        return {"intent": "general", "preferred_content_types": []}
    aux = resolve_aux_llm(model=model, api_base_url=api_base_url, api_key=api_key)
    try:
        response = await asyncio.wait_for(
            openclaw.chat(
                [{"role": "user", "content": query}],
                system_prompt=_ROUTER_PROMPT,
                model=aux["model"],
                api_base_url=aux["api_base_url"],
                api_key=aux["api_key"],
                temperature=0,
                max_tokens=60,
            ),
            timeout=AUX_LLM_TIMEOUT,
        )
        content = ((response.get("choices") or [{}])[0].get("message") or {}).get("content", "")
        return parse_intent_response(content)
    except Exception:
        return {"intent": "general", "preferred_content_types": []}


def apply_intent_preference(
    reranked: list[tuple[str, float]],
    intent_result: dict | None,
    chunk_content_types: dict[str, str],
    *,
    boost: float = INTENT_BOOST,
) -> list[tuple[str, float]]:
    """Apply a bounded score boost to candidates matching the routed intent's content types."""
    preferred = set((intent_result or {}).get("preferred_content_types") or ())
    if not preferred or not reranked:
        return reranked
    adjusted = [
        (cid, min(1.0, score + boost) if chunk_content_types.get(cid) in preferred else score)
        for cid, score in reranked
    ]
    return sorted(adjusted, key=lambda item: (-item[1], item[0]))
