"""Execute and replay a standard-search request using durable checkpoints."""

import asyncio
import json
import logging
import random
from contextlib import aclosing
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from functools import partial
from time import monotonic, perf_counter

import httpx
from anyio import CancelScope, create_task_group, fail_after, move_on_after, sleep
from anyio.to_thread import run_sync

from app.config import settings
from app.services.chroma_service import chroma
from app.services.openclaw_client import openclaw
from app.services.protocol_attachment import extract_protocol_attachment
from app.services.protocol_cache import (
    build_cache_key,
    is_cacheable_request,
    lookup_protocol_cache,
    save_protocol_cache,
)
from app.services.protocol_chat import (
    ProtocolCitations,
    load_protocol_passages,
    retrieve_protocol_evidence,
    rewrite_and_route_chinese_query,
)
from app.services.protocol_decompose import should_decompose_query
from app.services.protocol_index import open_protocol_index
from app.services.protocol_retrieval import CONTEXT_TOP_K, ProtocolRerankError, retrieval_parameters
from app.services.protocol_scope import ProtocolScopeUnavailable, requested_protocol_scope
from app.services.protocol_sufficiency import (
    INSUFFICIENT_MESSAGE, JUDGE_CANDIDATE_LIMIT, judge_protocol_evidence, needs_sufficiency_review,
)
from app.services import protocol_run_store as store


logger = logging.getLogger(__name__)
_workers = {}
_slots = asyncio.Semaphore(2)
_WAIT_LIMIT = 10
_REQUEST_TIMEOUT = 180
_CONTEXT_BYTES = 120000
_ANSWER_LIMIT = 65536
_DEEPSEEK_WEB_SEARCH_TOOLS = [{"type": "deepseek_web_search", "name": "deepseek_web_search"}]
_FALLBACK_SYSTEM_SUFFIX = (
    "\n\n【降级说明】本次未在本地 3GPP 协议库中命中足够直接的原文证据。"
    "请结合联网搜索能力（如可用）与无线通信专业知识为用户作答。"
    "严禁伪造 [S1] 这类内部协议引用标记，也不要编造未经核实的精确子条款号或页码；"
    "如有不确定之处请如实说明。"
)


def _build_fallback_notice(reason: str, missing_specs: list[str] | None = None) -> str:
    if reason == "unindexed_spec" and missing_specs:
        specs = "、".join(missing_specs)
        return (
            f"> **说明**：当前 3GPP 协议库尚未收录 {specs}。"
            "以下回答通过联网搜索/模型通用知识生成，不含本库 3GPP 原文条款引用，关键细节请以官方规范原文为准。\n\n"
        )
    return (
        "> **说明**：当前 3GPP 协议库中未检索到足够直接的原文证据支撑该问题。"
        "以下回答通过联网搜索/模型通用知识生成，不含本库 3GPP 原文条款引用，关键细节请以官方规范原文为准。\n\n"
    )


class StageError(Exception):
    def __init__(self, kind):
        super().__init__(kind)
        self.kind = kind


def _failure(error):
    if isinstance(error, ProtocolRerankError):
        error = error.__cause__
    if isinstance(error, httpx.HTTPStatusError):
        if error.response.status_code == 402:
            return "billing", None
        if error.response.status_code in {400, 403}:
            try:
                payload = error.response.json()
            except (ValueError, httpx.ResponseNotRead):
                payload = None
            detail = payload.get("error", payload) if isinstance(payload, dict) else None
            if isinstance(detail, dict) and detail.get("code") in ("Arrearage", "isv.OUT_OF_SERVICE"):
                return "billing", None
        if error.response.status_code in {429, 503}:
            retry_after = error.response.headers.get("Retry-After")
            if retry_after:
                try:
                    return "transient", max(0, int(retry_after))
                except ValueError:
                    try:
                        return "transient", max(0, parsedate_to_datetime(retry_after).timestamp() - datetime.now(timezone.utc).timestamp())
                    except (ValueError, TypeError, OverflowError):
                        pass
            return "transient", random.uniform(0.25, 0.75)
        return ("unknown" if error.response.status_code >= 500 else "permanent"), None
    if isinstance(error, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)):
        return "transient", random.uniform(0.25, 0.75)
    if isinstance(error, httpx.TransportError):
        return "unknown", None
    if isinstance(error, StageError):
        return error.kind, None
    if isinstance(error, ProtocolScopeUnavailable):
        return "scope_unavailable", None
    return "permanent", None


async def _retry(run, stage, error):
    kind, delay = _failure(error)
    if delay is not None and delay <= _WAIT_LIMIT and run.attempts.get(stage, 0) < 2:
        await store.clear_in_flight(run)
        await sleep(delay)
        return
    raise StageError(kind) from error


async def _step(run, stage, operation, *, remote=False):
    found, value = await store.read_checkpoint(run.request_id, stage)
    if found:
        return value
    while True:
        await store.start_stage(run, stage, remote=remote)
        start = perf_counter()
        try:
            value = await operation()
        except Exception as error:
            await _retry(run, stage, error)
            continue
        await store.save_checkpoint(run, stage, value, round((perf_counter() - start) * 1000))
        return value


async def _prepare_prompt(run, key=None):
    make_step = partial(_step, run)

    async def attachments():
        sections = []
        remaining = 30000
        for file in run.inputs["files"]:
            if remaining <= 0:
                break
            try:
                text = await extract_protocol_attachment(file["path"], file["name"], file["type"], min(12000, remaining))
            except TimeoutError:
                text = "[附件提取超时]"
            except OSError:
                text = "[附件不可读取]"
            text = (text.strip() or "[未能提取附件文字]")[:min(12000, remaining)]
            sections.append(f"--- 文件：{file['name']} ---\n{text}")
            remaining -= len(text)
        return "\n\n".join(sections)

    async def index():
        collection = await run_sync(lambda: open_protocol_index(chroma.client))
        return {
            "collection": collection.name, "index_metadata": dict(collection.metadata or {}),
            "parameters": retrieval_parameters(),
        }

    files = await make_step("attachments", attachments)
    indexed = await make_step("index", index)
    if indexed["parameters"] != retrieval_parameters():
        raise StageError("configuration_changed")
    raw_query = run.inputs["query"]
    cache_key = None
    if is_cacheable_request(run.inputs, key):
        cache_key = build_cache_key(raw_query, indexed=indexed, inputs=run.inputs)
        if cache_key:
            cached = await make_step("cache_lookup", partial(lookup_protocol_cache, cache_key))
            if isinstance(cached, dict) and cached.get("answer") and cached.get("citations"):
                return {
                    "evidence": [],
                    "prompt": "",
                    "context_chunk_ids": list(cached.get("context_chunk_ids") or []),
                    "parameters": indexed["parameters"],
                    "cache_hit": True,
                    "cached_answer": cached["answer"],
                    "cached_citations": cached["citations"],
                    "cache_key": cache_key,
                }
    rewritten = await make_step(
        "query_rewrite",
        partial(
            rewrite_and_route_chinese_query,
            raw_query,
            model=run.inputs.get("model"),
            api_base_url=run.inputs.get("base_url"),
            api_key=key,
        ),
    )
    if isinstance(rewritten, dict):
        search_query = rewritten.get("query") or raw_query
        routed_intent = rewritten.get("intent")
    else:
        search_query = rewritten or raw_query
        routed_intent = None
    extra = {}
    if search_query != raw_query:
        extra["scope_query"] = raw_query
    if routed_intent is not None:
        extra["intent"] = routed_intent
    def _degraded_prepared(reason: str, parameters: dict, missing_specs: list[str] | None = None) -> dict:
        fallback_prompt = run.inputs["prompt"] + "\n\n" + files + _FALLBACK_SYSTEM_SUFFIX
        input_bytes = len(fallback_prompt.encode()) + sum(
            len(message["content"].encode()) for message in run.inputs["messages"]
        )
        if input_bytes > _CONTEXT_BYTES:
            raise StageError("context_limit")
        return {
            "evidence": [],
            "prompt": fallback_prompt,
            "context_chunk_ids": [],
            "parameters": parameters,
            "degraded_fallback": True,
            "fallback_reason": reason,
            "fallback_notice": _build_fallback_notice(reason, missing_specs),
            **({"missing_specs": missing_specs} if missing_specs else {}),
        }

    try:
        result = await retrieve_protocol_evidence(search_query, collection=indexed["collection"], step=make_step, **extra)
    except ProtocolScopeUnavailable:
        if requested_protocol_scope(raw_query):
            raise
        found_scope, saved_scope = await store.read_checkpoint(run.request_id, "scope")
        if not found_scope or not isinstance(saved_scope, dict):
            raise
        avail = saved_scope.get("available_versions") or {}
        missing_specs = [m["spec"] for m in (saved_scope.get("missing") or []) if m.get("spec")]
        if not missing_specs or any(avail.get(spec) for spec in missing_specs):
            raise
        return _degraded_prepared("unindexed_spec", indexed["parameters"], missing_specs)

    evidence = result["evidence"]
    rerank_trace = (result.get("trace") or {}).get("rerank") or []
    explicit_scope = requested_protocol_scope(raw_query)
    explicit_specs = {s.get("spec") for s in explicit_scope if not s.get("exclude") and s.get("spec")}
    sufficiency_note = ""
    insufficient_message = ""
    is_paired_comparison = len(evidence) > CONTEXT_TOP_K
    if rerank_trace and not is_paired_comparison:
        verdict = needs_sufficiency_review(rerank_trace, evidence, explicit_single_spec=len(explicit_specs) == 1)
        if verdict == "insufficient":
            if not explicit_scope:
                return _degraded_prepared("insufficient_evidence", result["parameters"])
            evidence = []
            insufficient_message = INSUFFICIENT_MESSAGE
        elif verdict == "review":
            candidate_ids = [row["chunk_id"] for row in rerank_trace[:JUDGE_CANDIDATE_LIMIT]]

            async def _judge():
                try:
                    candidates = await load_protocol_passages(candidate_ids, collection=indexed["collection"])
                except Exception:
                    candidates = evidence
                allowed = {row["chunk_id"] for row in candidates}
                return await judge_protocol_evidence(
                    raw_query,
                    candidates,
                    allowed_ids=allowed,
                    limit=min(CONTEXT_TOP_K, len(evidence) or CONTEXT_TOP_K),
                    model=run.inputs.get("model"),
                    api_base_url=run.inputs.get("base_url"),
                    api_key=key,
                )

            judged = await make_step("sufficiency", _judge)
            if judged.get("status") == "insufficient":
                if not explicit_scope:
                    return _degraded_prepared("insufficient_evidence", result["parameters"])
                evidence = []
                insufficient_message = INSUFFICIENT_MESSAGE
            elif judged.get("chunk_ids"):
                try:
                    loaded = await load_protocol_passages(judged["chunk_ids"], collection=indexed["collection"])
                    if loaded:
                        evidence = loaded
                except Exception:
                    by_id = {row["chunk_id"]: row for row in evidence}
                    reordered = [by_id[cid] for cid in judged["chunk_ids"] if cid in by_id]
                    if reordered:
                        evidence = reordered
                if judged.get("status") == "partial" and judged.get("gap_note"):
                    clean_gap = " ".join(str(judged["gap_note"]).split())[:240]
                    sufficiency_note = f"\n\n注意：当前证据仅部分支持问题，请只回答有证据支撑的部分，并明确说明缺口（{clean_gap}）。"

    if not evidence:
        if not explicit_scope:
            return _degraded_prepared("insufficient_evidence", result["parameters"])
        insufficient_message = insufficient_message or INSUFFICIENT_MESSAGE

    renderer = ProtocolCitations(evidence)
    prompt = run.inputs["prompt"] + "\n\n" + files + renderer.prompt + sufficiency_note
    input_bytes = len(prompt.encode()) + sum(len(message["content"].encode()) for message in run.inputs["messages"])
    if input_bytes > _CONTEXT_BYTES:
        raise StageError("context_limit")
    return {
        "evidence": [{"chunk_id": row["chunk_id"], "metadata": row["metadata"]} for row in evidence],
        "prompt": prompt,
        "context_chunk_ids": [row["chunk_id"] for row in evidence],
        "parameters": result["parameters"],
        **({"insufficient_message": insufficient_message} if insufficient_message else {}),
        **({"cache_key": cache_key, "cache_indexed": indexed} if cache_key else {}),
    }


async def _answer(run, prepared, key):
    found, citations = await store.read_checkpoint(run.request_id, "generation")
    if found:
        return citations
    if run.inputs.get("base_url") and not key:
        raise StageError("credential")

    if prepared.get("cache_hit"):
        start = perf_counter()
        await store.start_stage(run, "generation", remote=False)
        await store.append_event(run, None)
        await store.record_generation_dispatch(run, "acknowledged")
        await store.append_event(run, prepared["cached_answer"])
        cached_citations = prepared["cached_citations"]
        await store.save_checkpoint(run, "generation", cached_citations, round((perf_counter() - start) * 1000))
        return cached_citations

    is_degraded = bool(prepared.get("degraded_fallback"))
    web_search_disabled = False
    while True:
        await store.start_stage(run, "generation", remote=bool(prepared["evidence"]) or is_degraded)
        await store.append_event(run, None)
        start = flush_at = perf_counter()
        renderer = ProtocolCitations(prepared["evidence"])
        buffer = ""
        notice_pending = prepared.get("fallback_notice") or "" if is_degraded else ""
        answer_parts = []
        emitted = False
        acknowledged = False
        length = 0

        async def acknowledge():
            nonlocal acknowledged
            if not acknowledged:
                await store.record_generation_dispatch(run, "acknowledged")
                acknowledged = True

        try:
            if not prepared["evidence"] and not is_degraded:
                buffer = prepared.get("insufficient_message") or "未检索到可用于回答的 3GPP 协议证据。"
            else:
                await store.record_generation_dispatch(run, "dispatch_unknown")
                want_tools = is_degraded and settings.protocol_fallback_web_search_enabled and not web_search_disabled
                tool_modes = [True, False] if want_tools else [False]
                for idx, use_tools in enumerate(tool_modes):
                    stream_kwargs = {"tools": _DEEPSEEK_WEB_SEARCH_TOOLS} if use_tools else {}
                    try:
                        stream = openclaw.chat_stream(
                            run.inputs["messages"], system_prompt=prepared["prompt"], user_id=run.session_id,
                            model=run.inputs["model"], api_base_url=run.inputs.get("base_url"), api_key=key,
                            require_complete=True, on_accepted=acknowledge, max_tokens=4096, **stream_kwargs,
                        )
                        async with aclosing(stream):
                            async for token in stream:
                                if not acknowledged:
                                    await acknowledge()
                                visible = renderer.consume(token)
                                if notice_pending and visible.strip():
                                    visible = notice_pending + visible
                                    notice_pending = ""
                                length += len(visible)
                                if length > _ANSWER_LIMIT:
                                    raise StageError("interrupted")
                                buffer += visible
                                if visible:
                                    answer_parts.append(visible)
                                if buffer and (
                                    (not emitted and buffer.strip())
                                    or len(buffer) >= 2048
                                    or perf_counter() - flush_at >= 0.35
                                ):
                                    await store.append_event(run, buffer)
                                    buffer, emitted, flush_at = "", True, perf_counter()
                        if not (emitted or buffer.strip()):
                            raise StageError("interrupted")
                        break
                    except Exception as tool_error:
                        can_retry_toolless = (
                            use_tools
                            and idx + 1 < len(tool_modes)
                            and not emitted
                            and not buffer.strip()
                            and (
                                isinstance(tool_error, RuntimeError)
                                or (
                                    isinstance(tool_error, httpx.HTTPStatusError)
                                    and tool_error.response.status_code in {400, 422}
                                    and _failure(tool_error)[0] != "billing"
                                )
                            )
                        )
                        if can_retry_toolless:
                            logger.info(
                                "Protocol fallback web search tool unsupported (%s); retrying without tools",
                                type(tool_error).__name__,
                            )
                            web_search_disabled = True
                            renderer = ProtocolCitations(prepared["evidence"])
                            buffer = ""
                            answer_parts = []
                            length = 0
                            notice_pending = prepared.get("fallback_notice") or ""
                            continue
                        raise
            suffix, citations = renderer.finish()
        except LeaseLost:
            raise
        except Exception as error:
            if buffer:
                await store.append_event(run, buffer)
            if emitted or buffer:
                raise StageError("interrupted") from error
            if isinstance(error, RuntimeError):
                raise StageError("unknown") from error
            await _retry(run, "generation", error)
            continue
        if buffer or suffix:
            await store.append_event(run, buffer + suffix)
            if suffix:
                answer_parts.append(suffix)
        await store.save_checkpoint(run, "generation", citations, round((perf_counter() - start) * 1000))
        if prepared.get("cache_key") and citations:
            await save_protocol_cache(
                prepared["cache_key"],
                query=run.inputs["query"],
                indexed=prepared.get("cache_indexed") or {},
                model=run.inputs.get("model") or "",
                answer="".join(answer_parts),
                citations=citations,
                context_chunk_ids=prepared.get("context_chunk_ids") or [],
            )
        return citations


LeaseLost = store.LeaseLost


async def _heartbeat(run, scope):
    while True:
        await sleep(2)
        try:
            await store.heartbeat(run)
        except Exception:
            scope.cancel()
            return


async def _execute(run, key, handle):
    status, kind, citations = "paused", None, None
    with CancelScope() as scope:
        handle["scope"] = scope
        if handle.get("stop"):
            scope.cancel()
        async with create_task_group() as group:
            group.start_soon(_heartbeat, run, scope)
            try:
                with fail_after(_REQUEST_TIMEOUT):
                    async with _slots:
                        if ("embedding" in run.attempts and "scope" not in run.attempts
                                and requested_protocol_scope(run.inputs["query"])):
                            raise StageError("configuration_changed")
                        if ("embedding" in run.attempts and "decompose" not in run.attempts
                                and should_decompose_query(run.inputs["query"])):
                            raise StageError("configuration_changed")
                        prepared = await _step(run, "prompt", partial(_prepare_prompt, run, key))
                        citations = await _answer(run, prepared, key)
                status = "complete"
            except LeaseLost:
                pass
            except Exception as error:
                status = "generation_interrupted" if run.stage == "generation" else "search_failed"
                if isinstance(error, TimeoutError):
                    kind = "unknown" if run.in_flight else "transient"
                else:
                    kind = _failure(error)[0]
                logger.warning("Protocol request %s failed at %s (%s)", run.request_id, run.stage, kind)
            finally:
                group.cancel_scope.cancel()

    if status == "paused" and run.in_flight:
        status = "generation_interrupted" if run.stage == "generation" else "search_failed"
        kind = "interrupted" if run.stage == "generation" else "unknown"
    try:
        with move_on_after(5, shield=True):
            await store.finalize(run, status, kind, citations, worker=True)
            current = await store.read_run(run.request_id)
            if current.status == "cancel_requested" and current.lease == run.lease:
                await store.finalize(run, "canceled", "user", worker=True)
    except Exception as error:
        logger.warning("Protocol request %s could not save its final state (%s)", run.request_id, type(error).__name__)
    finally:
        if _workers.get(run.request_id) is handle:
            _workers.pop(run.request_id, None)


def stop_protocol_worker(request_id, worker=None):
    handle = _workers.get(request_id)
    if handle and (worker is None or worker is handle["task"]):
        handle["stop"] = True
        if "scope" in handle:
            handle["scope"].cancel()


async def stop_protocol_workers():
    tasks = []
    for request_id, handle in list(_workers.items()):
        stop_protocol_worker(request_id)
        tasks.append(handle["task"])
    if tasks:
        await asyncio.wait(tasks, timeout=5)


async def maintain_protocol_runs():
    while True:
        try:
            await store.prune_checkpoints()
        except Exception as error:
            logger.warning("Protocol checkpoint cleanup failed (%s)", type(error).__name__)
        await sleep(60)


def _frame(data):
    return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"


async def stream_protocol_request(request_id, after, retry, key):
    worker = None
    worker_lease = None
    recovered = False
    heartbeat_at = monotonic()
    try:
        yield _frame({"request_id": request_id})
        while True:
            run = await store.read_run(request_id)
            worker_finished = worker is not None and worker.done()
            give_up = recovered and worker_finished and run.status == "running" and run.lease == worker_lease
            missing_key = False
            if (worker is None or worker_finished) and not give_up and run.status not in store.TERMINAL:
                if run.inputs.get("base_url") and not key:
                    missing_key = True
                    if not store.has_active_lease(run):
                        generation_saved, _ = await store.read_checkpoint(request_id, "generation")
                        missing_key = not generation_saved
                paused_here = run.status == "paused" and worker_finished
                lease = None if paused_here else await store.claim(run, retry, allow_work=not missing_key)
                if not lease and retry and not missing_key and run.status == "running" and run.in_flight:
                    current = await store.read_run(request_id)
                    if current.error_kind == "unknown" and current.lease is None:
                        lease = await store.claim(current, retry=True)
                if lease:
                    retry = False
                    recovered = worker_finished
                    worker_lease = lease
                    claimed = await store.read_run(request_id)
                    handle = {}
                    _workers[request_id] = handle
                    worker = asyncio.create_task(_execute(claimed, key, handle))
                    handle["task"] = worker
            for event in await store.read_events(request_id, after):
                after = event.seq
                yield _frame({"seq": event.seq, "attempt": event.attempt, **(
                    {"reset": True} if event.token is None else {"token": event.token}
                )})
            run = await store.read_run(request_id)
            give_up = give_up and run.status == "running" and run.lease == worker_lease
            needs_key = missing_key and not store.has_active_lease(run) and (
                run.status in {"queued", "paused", "running"} or run.error_kind in store.RETRYABLE
            )
            if (run.status in store.TERMINAL | store.FAILED or needs_key or give_up
                    or (run.status == "paused" and worker is not None and worker.done())):
                if after < run.last_seq and run.inputs:
                    continue
                done = await store.done_payload(run)
                if needs_key and done["status"] not in store.TERMINAL:
                    done.update(retryable=True, error_kind="credential")
                elif give_up and done["status"] == "running":
                    done.update(status="paused", retryable=True, error_kind="unknown" if run.in_flight else "transient")
                yield _frame(done)
                break
            if monotonic() - heartbeat_at >= 12:
                yield ": keepalive\n\n"
                heartbeat_at = monotonic()
            await sleep(0.15)
    finally:
        if worker is not None and not worker.done():
            stop_protocol_worker(request_id, worker)
            with move_on_after(3, shield=True):
                await asyncio.shield(worker)
