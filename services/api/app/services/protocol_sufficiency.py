"""Post-rerank evidence sufficiency judgment and cross-protocol primary selection."""

import asyncio
import json
import re

from app.services.openclaw_client import openclaw
from app.services.protocol_aux import AUX_LLM_TIMEOUT, resolve_aux_llm


# Initial conservative thresholds; calibrate against labeled evaluation sets before tuning.
INSUFFICIENT_SCORE_THRESHOLD = 0.15
UNCERTAIN_SCORE_THRESHOLD = 0.72
HIGH_CONFIDENCE_SAME_SERIES_THRESHOLD = 0.85
JUDGE_CANDIDATE_LIMIT = 15
_TS_SERIES = re.compile(r"\bTS\s*(\d{2})\.\d+", re.I)
INSUFFICIENT_MESSAGE = (
    "当前索引证据不足，无法可靠回答该问题。"
    "请补充具体的 3GPP 规范号（如 TS 23.501、TS 23.502、TS 29.512）、Release/版本号或具体业务场景后重试。"
)

_JSON_BLOCK = re.compile(r"\{.*\}", re.S)
_JUDGE_PROMPT = (
    "You are a strict 3GPP evidence selector. Given the user's question and a numbered list of candidate "
    "3GPP specification passages (already reranked), decide whether the candidates sufficiently answer "
    "the question and select the best chunk IDs.\n"
    "Rules:\n"
    "1. primary_chunk_ids: passages that directly define or specify the asked interface, procedure, "
    "trigger timing, field, or behavior. Passages that merely mention the same term in an unrelated "
    "subclause (e.g., resource cleanup when asked for HTTP method/path/response) must NOT be primary.\n"
    "2. supporting_chunk_ids: passages that genuinely add conditions, steps, or cross-spec context.\n"
    "3. If the question asks two sub-questions across different specs (e.g. trigger timing in TS 23.502 "
    "and API details in TS 29.512), select primary evidence for BOTH sub-questions.\n"
    "4. Only output chunk_ids that appear verbatim in the candidate list. Total selected IDs <= 5.\n"
    "5. Output strict JSON only: "
    '{"status":"sufficient"|"partial"|"insufficient","primary_chunk_ids":[...],"supporting_chunk_ids":[...],"gap_note":"..."}'
)


def needs_sufficiency_review(rerank_trace: list[dict], evidence: list[dict], *, explicit_single_spec: bool = False) -> str:
    """Return 'insufficient', 'review', or 'sufficient' based on rerank scores and cross-spec spread."""
    if not rerank_trace or not evidence:
        return "insufficient"
    top_score = rerank_trace[0].get("score")
    if isinstance(top_score, (int, float)) and top_score < INSUFFICIENT_SCORE_THRESHOLD:
        return "insufficient"
    if isinstance(top_score, (int, float)) and top_score < UNCERTAIN_SCORE_THRESHOLD:
        return "review"
    if not explicit_single_spec:
        specs = {row.get("metadata", {}).get("spec") for row in evidence if row.get("metadata", {}).get("spec")}
        if len(specs) > 1:
            if isinstance(top_score, (int, float)) and top_score >= HIGH_CONFIDENCE_SAME_SERIES_THRESHOLD:
                series = {m.group(1) for spec in specs if (m := _TS_SERIES.search(str(spec)))}
                if len(series) == 1 and len(series) == len({(m.group(1) if (m := _TS_SERIES.search(str(s))) else s) for s in specs}):
                    return "sufficient"
            return "review"
    return "sufficient"


def validate_judgment(raw_text: str, allowed_ids: set[str], *, limit: int = 5) -> dict:
    """Hard-validate model JSON output against allowed candidate IDs and budget."""
    match = _JSON_BLOCK.search(raw_text or "")
    if not match:
        return {"status": "fallback", "chunk_ids": None, "gap_note": ""}
    try:
        payload = json.loads(match.group(0))
    except ValueError:
        return {"status": "fallback", "chunk_ids": None, "gap_note": ""}
    if not isinstance(payload, dict):
        return {"status": "fallback", "chunk_ids": None, "gap_note": ""}

    status = payload.get("status")
    if status not in {"sufficient", "partial", "insufficient"}:
        return {"status": "fallback", "chunk_ids": None, "gap_note": ""}

    def _clean(items):
        if not isinstance(items, list):
            return []
        valid = []
        for item in items:
            if isinstance(item, str) and item in allowed_ids and item not in valid:
                valid.append(item)
        return valid

    primary = _clean(payload.get("primary_chunk_ids"))
    supporting = [cid for cid in _clean(payload.get("supporting_chunk_ids")) if cid not in primary]
    selected = (primary + supporting)[:limit]
    gap_note = payload.get("gap_note") if isinstance(payload.get("gap_note"), str) else ""
    gap_note = gap_note.strip()[:300]

    if status == "insufficient" and not primary:
        return {"status": "insufficient", "chunk_ids": [], "gap_note": gap_note}
    if not selected:
        return {"status": "fallback", "chunk_ids": None, "gap_note": ""}
    return {
        "status": "partial" if status == "insufficient" else status,
        "chunk_ids": selected,
        "primary_chunk_ids": primary[:limit],
        "supporting_chunk_ids": supporting[: max(0, limit - len(primary))],
        "gap_note": gap_note,
    }


async def judge_protocol_evidence(
    question: str,
    candidates: list[dict],
    *,
    allowed_ids: set[str],
    limit: int = 5,
    model: str | None = None,
    api_base_url: str | None = None,
    api_key: str | None = None,
) -> dict:
    """Ask the LLM to judge sufficiency and choose primary/supporting chunk IDs, then hard-validate."""
    if not candidates or not allowed_ids:
        return {"status": "fallback", "chunk_ids": None, "gap_note": ""}
    cards = []
    for row in candidates[:JUDGE_CANDIDATE_LIMIT]:
        cid = row["chunk_id"]
        if cid not in allowed_ids:
            continue
        meta = row.get("metadata") or {}
        snippet = " ".join((row.get("text") or "").split())[:360]
        cards.append({
            "chunk_id": cid,
            "spec": meta.get("spec"),
            "version": meta.get("version"),
            "clause": meta.get("clause"),
            "section_path": meta.get("section_path", ""),
            "text": snippet,
        })
    if not cards:
        return {"status": "fallback", "chunk_ids": None, "gap_note": ""}

    user_msg = json.dumps({"question": question, "candidates": cards}, ensure_ascii=False)
    aux = resolve_aux_llm(model=model, api_base_url=api_base_url, api_key=api_key)
    try:
        response = await asyncio.wait_for(
            openclaw.chat(
                [{"role": "user", "content": user_msg}],
                system_prompt=_JUDGE_PROMPT,
                model=aux["model"],
                api_base_url=aux["api_base_url"],
                api_key=aux["api_key"],
                temperature=0,
                max_tokens=300,
            ),
            timeout=AUX_LLM_TIMEOUT,
        )
        content = ((response.get("choices") or [{}])[0].get("message") or {}).get("content", "")
    except Exception:
        return {"status": "fallback", "chunk_ids": None, "gap_note": ""}
    return validate_judgment(content, allowed_ids, limit=limit)
