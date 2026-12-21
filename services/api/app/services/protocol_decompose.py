"""Lightweight sub-query decomposition for compound/multi-hop 3GPP protocol questions."""

import asyncio
import json
import re

from app.services.openclaw_client import openclaw
from app.services.protocol_aux import AUX_LLM_TIMEOUT, resolve_aux_llm


MAX_SUB_QUERIES = 3
_HAS_CJK = re.compile(r"[\u4e00-\u9fff]")
_JSON_BLOCK = re.compile(r"\{.*\}", re.S)
_SPEC_NUM = re.compile(r"(?<![A-Za-z0-9])TS\s*(\d{2}[.．]\d{3})(?!\d|[.．]\d)", re.I)
_RELEASE_NUM = re.compile(r"(?<![A-Za-z0-9])(?:Rel(?:ease)?|R)[\s-]*(\d{2})(?!\d)", re.I)
_VERSION_NUM = re.compile(r"(?<![A-Za-z0-9])v(?:ersion)?\s*(\d{1,2}\.\d{1,2}\.\d{1,2})(?!\d|\.\d)", re.I)
_COMPOUND_SIGNAL = re.compile(
    r"(?:"
    r"\b(?:and\s+(?:also|how|what|when|which|where|why)|as\s+well\s+as|both\b.+\band\b|"
    r"compare|comparison|difference(?:s)?\s+between|versus|vs\.?)\b"
    r"|以及|同时(?:问|说明|对比|介绍|解释|给出)|并且|分别|对比|比较|区别|差异"
    r")",
    re.I,
)
_DECOMPOSE_PROMPT = (
    "You decompose complex or multi-part 3GPP protocol questions into 2 or 3 focused English search sub-queries.\n"
    "Rules:\n"
    "1. Only decompose if the user clearly asks multiple distinct technical sub-questions "
    "(e.g., trigger timing in one spec AND HTTP API/fields in another spec, or comparing two distinct mechanisms/procedures).\n"
    "2. If the question is a single focused topic (or just a broad overview of one topic), return an empty list.\n"
    "3. Each sub-query must be a concise English technical search query (<= 160 chars) preserving any exact TS numbers, "
    "Release/version numbers, clause numbers, and NF/API names from the user's question. "
    "Do NOT invent or add TS numbers, Release numbers, or version numbers that the user did not mention.\n"
    '4. Output strict JSON only: {"sub_queries": ["...", "..."]} or {"sub_queries": []}'
)


def should_decompose_query(query: str) -> bool:
    """Fast deterministic gate: only invoke LLM decomposition on compound/multi-spec questions."""
    text = (query or "").strip()
    if len(text) < 16:
        return False

    specs = {m.group(1).replace("．", ".") for m in _SPEC_NUM.finditer(text)}
    if len(specs) >= 2:
        return True

    question_marks = text.count("?") + text.count("？")
    has_compound = bool(_COMPOUND_SIGNAL.search(text)) or question_marks >= 2
    if not has_compound:
        return False

    # Pure single-spec release/version comparison is already handled by paired-clause comparison.
    releases = {m.group(1) for m in _RELEASE_NUM.finditer(text)}
    versions = {m.group(1) for m in _VERSION_NUM.finditer(text)}
    if len(specs) <= 1 and (len(releases) >= 2 or len(versions) >= 2) and question_marks < 2:
        if not re.search(r"(?:以及|并且|同时|and\s+(?:how|what|when|which|where|why))", text, re.I):
            return False

    return True


_STRIP_SPEC = re.compile(r"(?<![A-Za-z0-9])(?:3GPP\s+)?TS\s*(\d{2}[.．]\d{3})(?!\d|[.．]\d)", re.I)
_STRIP_REL = re.compile(r"(?<![A-Za-z0-9])(?:Rel(?:ease)?|R)[\s-]*(\d{2})(?!\d)", re.I)
_STRIP_VER = re.compile(r"(?<![A-Za-z0-9])v(?:ersion)?\s*(\d{1,2}\.\d{1,2}\.\d{1,2})(?!\d|\.\d)", re.I)


def _strip_unmentioned_refs(
    sub_query: str,
    allowed_specs: set[str],
    allowed_releases: set[str],
    allowed_versions: set[str],
) -> str:
    text = _STRIP_SPEC.sub(
        lambda m: m.group(0) if m.group(1).replace("．", ".") in allowed_specs else "", sub_query
    )
    text = _STRIP_REL.sub(lambda m: m.group(0) if m.group(1) in allowed_releases else "", text)
    text = _STRIP_VER.sub(lambda m: m.group(0) if m.group(1) in allowed_versions else "", text)
    return " ".join(text.split())


def parse_sub_queries(raw_text: str, original_query: str = "") -> list[str]:
    """Hard-validate LLM JSON output: 2-3 concise, unique, non-CJK sub-queries, else []."""
    match = _JSON_BLOCK.search(raw_text or "")
    if not match:
        return []
    try:
        payload = json.loads(match.group(0))
    except ValueError:
        return []
    if not isinstance(payload, dict):
        return []
    items = payload.get("sub_queries")
    if not isinstance(items, list):
        return []

    allowed_specs = {m.group(1).replace("．", ".") for m in _SPEC_NUM.finditer(original_query or "")}
    allowed_releases = {m.group(1) for m in _RELEASE_NUM.finditer(original_query or "")}
    allowed_versions = {m.group(1) for m in _VERSION_NUM.finditer(original_query or "")}
    orig_norm = " ".join((original_query or "").lower().split())
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, str):
            continue
        text = " ".join(item.strip().strip('"').strip("'").split())
        text = _strip_unmentioned_refs(text, allowed_specs, allowed_releases, allowed_versions)
        if not text or len(text) > 200 or _HAS_CJK.search(text):
            continue
        key = text.lower()
        if key in seen or key == orig_norm:
            continue
        seen.add(key)
        cleaned.append(text)
        if len(cleaned) >= MAX_SUB_QUERIES:
            break

    return cleaned if len(cleaned) >= 2 else []


async def decompose_protocol_query(
    query: str,
    *,
    model: str | None = None,
    api_base_url: str | None = None,
    api_key: str | None = None,
) -> list[str]:
    """Decompose a compound 3GPP question into 2-3 English search sub-queries; returns [] on skip/error."""
    if not should_decompose_query(query):
        return []
    aux = resolve_aux_llm(model=model, api_base_url=api_base_url, api_key=api_key)
    try:
        response = await asyncio.wait_for(
            openclaw.chat(
                [{"role": "user", "content": query}],
                system_prompt=_DECOMPOSE_PROMPT,
                model=aux["model"],
                api_base_url=aux["api_base_url"],
                api_key=aux["api_key"],
                temperature=0,
                max_tokens=200,
            ),
            timeout=AUX_LLM_TIMEOUT,
        )
        content = ((response.get("choices") or [{}])[0].get("message") or {}).get("content", "")
        return parse_sub_queries(content, query)
    except Exception:
        return []
