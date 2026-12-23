"""Chat routes — 标准检索走 3GPP 协议检索管线，其余工作模式走 Agent 编排层，对话模式走简单薄转发。"""
import hashlib
import json
import re
from urllib.parse import quote, urlsplit
from uuid import UUID

from anyio import CancelScope
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import async_session, get_db
from app.models.analytics import Analytics
from app.models.session import Session
from app.models.message import Message, MessageRole
from app.models.file import File
from app.models.base import new_uuid
from app.models.protocol_run import ProtocolRun
from app.models.protocol_search_log import ProtocolSearchLog
from app.services.file_preview import extract_text
from app.services.openclaw_client import openclaw
from app.services.protocol_run import stop_protocol_worker, stream_protocol_request
from app.services.protocol_run_store import read_run, request_cancel
from app.agent.orchestrator import run_agent_stream
from app.config import settings
from app.services.site_usage import record_activity
from app.limiter import limiter
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api/chat", tags=["chat"])


class ChatRequest(BaseModel):
    session_id: str
    message: str
    file_ids: list[str] = []
    mode: str = "talk"
    tool: str | None = None
    model: str | None = None
    api_base_url: str | None = None
    api_key: str | None = None
    request_id: UUID | None = None


class ProtocolResume(BaseModel):
    after: int = Field(default=0, ge=0)
    retry: bool = False
    api_key: str | None = None


def _tool_marker(tool: str | None) -> str:
    return f"[[TOOL:{tool}]]\n" if tool in {"search", "homework"} else ""


def _strip_markers(content: str) -> str:
    text = content or ""
    while True:
        updated = re.sub(r"^\[\[(?:FILES:[^\]]+|TOOL:(?:search|homework))\]\]\n?", "", text)
        if updated == text:
            return text
        text = updated


def _file_marker(files: list[File]) -> str:
    if not files:
        return ""
    metadata = [
        {
            "id": file.id,
            "name": file.filename,
            "size": file.size,
            "content_type": file.content_type or "",
        }
        for file in files
    ]
    return f"[[FILES:{quote(json.dumps(metadata, ensure_ascii=False), safe='')}]]\n"


def _strip_file_marker(content: str) -> str:
    match = re.match(r"^\[\[FILES:[^\]]+\]\]\n?", content or "")
    return _strip_markers(content)


def _build_file_context(files: list[File]) -> str:
    if not files:
        return ""
    sections: list[str] = []
    total = 0
    for file in files:
        text = extract_text(file.storage_path, file.filename, file.content_type).strip()
        if text:
            remaining = max(0, 30000 - total)
            if remaining <= 0:
                break
            text = text[:remaining]
            if len(text) > 12000:
                text = text[:12000] + "\n[文件内容过长，已截断]"
            sections.append(f"--- 文件：{file.filename} ---\n{text}")
            total += len(text)
        else:
            sections.append(f"--- 文件：{file.filename} ---\n[未能提取可读文本，请告知用户该文件无法直接读取]")
    if not sections:
        return ""
    return "\n\n用户本轮上传了以下资料，请优先结合资料内容回答：\n" + "\n\n".join(sections)


async def _get_session(session_id: str, user_id: str, db: AsyncSession) -> Session:
    result = await db.execute(select(Session).where(Session.id == session_id, Session.user_id == user_id))
    session = result.scalar_one_or_none()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    return session


def _protocol_response(request_id, *, after=0, retry=False, key=None):
    return StreamingResponse(
        stream_protocol_request(request_id, after, retry, key), media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no", "X-Protocol-Request-Id": request_id},
    )


async def _owned_protocol_run(request_id, user_id, db):
    run = await read_run(str(request_id))
    if run is None or run.user_id != user_id:
        raise HTTPException(status_code=404, detail="Protocol request not found")
    await _get_session(run.session_id, user_id, db)
    return run


async def _start_protocol(req, user_id, files, message_text, user_msg, db):
    if len(req.message) > 16000:
        raise HTTPException(status_code=413, detail="标准检索问题过长")
    if req.api_base_url:
        try:
            base = urlsplit(req.api_base_url)
            if (base.scheme not in {"http", "https"} or not base.hostname
                    or base.username is not None or base.password is not None or base.query or base.fragment):
                raise ValueError
        except ValueError:
            raise HTTPException(status_code=422, detail="自定义生成服务地址需要提供独立的 API Key") from None
    request_id = str(req.request_id) if req.request_id else new_uuid()
    model = req.model or settings.openclaw_model
    signature = hashlib.sha256(json.dumps(
        [req.session_id, req.message, req.file_ids, model, req.api_base_url], ensure_ascii=False,
    ).encode()).hexdigest()

    def existing(run):
        if run.user_id != user_id:
            raise HTTPException(status_code=404, detail="Protocol request not found")
        if run.input_hash != signature:
            raise HTTPException(status_code=409, detail="Protocol request ID is already in use")
        return _protocol_response(request_id, key=req.api_key)

    run = await db.get(ProtocolRun, request_id)
    if run:
        return existing(run)
    if req.api_base_url and not (req.api_key or "").strip():
        raise HTTPException(status_code=422, detail="自定义生成服务需要提供对应的 API Key")

    history = (await db.scalars(select(Message).where(Message.session_id == req.session_id).order_by(
        Message.created_at.desc(), Message.id.desc(),
    ).limit(19))).all()
    messages = []
    budget = 40000
    for message in history:
        if not budget:
            break
        text = _strip_markers(message.content)[:min(budget, 12000)]
        messages.append({"role": message.role.value, "content": text})
        budget -= len(text)
    messages.reverse()
    messages.append({"role": "user", "content": message_text})
    db.add_all([
        user_msg,
        ProtocolSearchLog(request_id=request_id, question=req.message, query=message_text, model=model),
        ProtocolRun(request_id=request_id, user_id=user_id, session_id=req.session_id, input_hash=signature, inputs={
            "query": message_text, "model": model, "base_url": req.api_base_url,
            "messages": messages, "prompt": settings.wireless_prompt,
            "files": [{"name": file.filename, "path": file.storage_path, "type": file.content_type} for file in files],
        }),
    ])
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        run = await db.get(ProtocolRun, request_id)
        if run is None:
            raise
        return existing(run)
    await record_activity("work")
    return _protocol_response(request_id, key=req.api_key)


@router.post("/protocol/{request_id}/resume")
async def resume_protocol(request_id: UUID, body: ProtocolResume, request: Request, db: AsyncSession = Depends(get_db)):
    run = await _owned_protocol_run(request_id, request.state.user_id, db)
    if body.after > run.last_seq:
        raise HTTPException(status_code=409, detail="Invalid protocol event cursor")
    return _protocol_response(run.request_id, after=body.after, retry=body.retry, key=(body.api_key or "").strip())


@router.post("/protocol/{request_id}/cancel")
async def cancel_protocol(request_id: UUID, request: Request, db: AsyncSession = Depends(get_db)):
    run = await _owned_protocol_run(request_id, request.state.user_id, db)
    status = await request_cancel(run)
    if status == "cancel_requested":
        stop_protocol_worker(run.request_id)
    return {"request_id": run.request_id, "status": status}


def _error_text(error: Exception) -> str:
    message = str(error).lower()
    if "timeout" in message or "timed out" in message:
        return "回复生成超时，请缩短问题或稍后重试"
    if "connection" in message or "refused" in message:
        return "AI 服务暂时不可用，请稍后重试 📡"
    if "401" in message or "unauthorized" in message:
        return "AI 服务认证失败，请检查 Gateway 配置"
    return f"服务异常：{str(error)}"


CHAT_MODE_PROMPT = (
    "当前处于 Chat Mode（对话模式）。\n"
    "定位：用于理解、讨论和探索，以文字、公式和思路为主。\n"
    "行为规范：\n"
    "- 重点帮助用户理解概念、讨论方案、梳理思路、推导和解释公式；\n"
    "- 只做解答与讨论：不调用工具，不操作文件，不运行仿真，不产出代码/日志/报告等交付物；\n"
    "- 如果用户需要实际执行（操作文件、运行仿真测试、生成代码或报告），"
    "请说明这需要切换到 Work Mode（工作模式）。"
)

WORK_MODE_PROMPT = (
    "当前处于 Work Mode（工作模式）。\n"
    "定位：用于实现、执行和交付。\n"
    "行为规范：\n"
    "- 目标是交付可用的结果：可操作文件、运行仿真测试，产出代码、日志和报告；\n"
    "- 优先调用可用工具获取真实结果（不确定参数先查询再执行），基于工具返回作答，不编造数值；\n"
    "- 回答需包含：做了什么、关键结果/产物、验证情况；"
    "产物用 save_artifact 保存为文件，并告诉用户在文件列表中下载。"
)


def _mode_prompt(mode: str) -> str:
    return WORK_MODE_PROMPT if mode == "work" else CHAT_MODE_PROMPT


@router.post("/stream")
@limiter.limit("1/second")
async def chat_stream(req: ChatRequest, request: Request, db: AsyncSession = Depends(get_db)):
    """工作模式经 Agent 编排层（记忆 + 工具 + 技能）生成回复；对话模式简单薄转发。"""
    user_id = request.state.user_id
    session = await _get_session(req.session_id, user_id, db)

    if session.mode is None:
        session.mode = "work" if session.project_id or req.mode == "work" else "chat"
    files: list[File] = []
    requested_ids = list(dict.fromkeys(req.file_ids))[:8]
    if requested_ids:
        result = await db.execute(select(File).where(File.id.in_(requested_ids), File.user_id == user_id))
        by_id = {file.id: file for file in result.scalars().all()}
        files = [by_id[file_id] for file_id in requested_ids if file_id in by_id]

    message_text = req.message.strip() or "请阅读并分析我上传的文件。"
    user_content = _tool_marker(req.tool) + _file_marker(files) + message_text
    user_msg = Message(session_id=session.id, role=MessageRole.user, content=user_content)
    if req.mode == "work" and req.tool == "search":
        return await _start_protocol(req, user_id, files, message_text, user_msg, db)
    db.add(user_msg)
    await db.commit()
    await record_activity("work" if req.mode == "work" else "chat")

    # 取短期历史（含刚保存的用户消息）
    result = await db.execute(
        select(Message).where(Message.session_id == session.id).order_by(Message.created_at)
    )
    history = result.scalars().all()
    recent_rounds = 10
    messages = [
        {"role": message.role.value, "content": _strip_markers(message.content)}
        for message in history[-(recent_rounds * 2):]
    ]

    mode_prompt = _mode_prompt(req.mode)
    tool_prompt = ""
    if req.mode == "work" and req.tool == "homework":
        tool_prompt = "\n\n已启用习题解答。请先识别题目条件，再分步骤推导，最后给出结论并检查结果。"
    system_prompt = settings.wireless_prompt + "\n\n" + mode_prompt + tool_prompt + _build_file_context(files)

    async def generate():
        # 工作模式：Agent 编排层（记忆 + 工具池 + Skills 库 + 工具循环）
        if req.mode == "work":
            answer = ""
            tool_calls: list[dict] = []
            try:
                async for event in run_agent_stream(
                    user_id,
                    session.id,
                    messages,
                    base_system_prompt=system_prompt,
                    model=req.model,
                    api_base_url=req.api_base_url,
                    api_key=req.api_key,
                    mode=req.mode,
                    tool=req.tool,
                ):
                    kind = event.get("event")
                    if kind in {"tool_start", "tool_end"}:
                        # 前端据此显示「正在执行工具：xxx」
                        payload = {
                            "tool": {
                                "phase": "start" if kind == "tool_start" else "end",
                                "name": event.get("name", ""),
                            }
                        }
                        if kind == "tool_end":
                            payload["tool"]["ok"] = event.get("ok", True)
                        yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                    elif kind == "answer":
                        answer = event.get("text", "")
                        tool_calls = event.get("tool_calls", [])
            except Exception as error:
                yield f"data: {json.dumps({'error': _error_text(error)}, ensure_ascii=False)}\n\n"
                return

            # 持久化 assistant 消息（含工具调用轨迹）+ analytics
            if answer:
                async with async_session() as save_session:
                    save_session.add(
                        Message(
                            session_id=session.id,
                            role=MessageRole.assistant,
                            content=answer,
                            tool_calls={"calls": tool_calls} if tool_calls else None,
                        )
                    )
                    save_session.add(
                        Analytics(
                            session_id=session.id,
                            user_id=user_id,
                            question=message_text,
                            answer=answer,
                        )
                    )
                    await save_session.commit()

            # SSE 逐字符输出最终答案
            for ch in answer:
                yield f"data: {json.dumps({'token': ch}, ensure_ascii=False)}\n\n"
            yield f"data: {json.dumps({'done': True, 'message_id': ''})}\n\n"
            return

        # 对话模式：简单薄转发（不套编排层）
        full_content = ""
        try:
            async for token in openclaw.chat_stream(
                messages,
                system_prompt=system_prompt,
                user_id=session.id,
                model=req.model,
                api_base_url=req.api_base_url,
                api_key=req.api_key,
            ):
                full_content += token
                yield f"data: {json.dumps({'token': token}, ensure_ascii=False)}\n\n"
        except Exception as error:
            yield f"data: {json.dumps({'error': _error_text(error)}, ensure_ascii=False)}\n\n"
            return
        finally:
            if full_content:
                with CancelScope(shield=True):
                    async with async_session() as save_session:
                        save_session.add(Message(session_id=session.id, role=MessageRole.assistant, content=full_content))
                        save_session.add(
                            Analytics(session_id=session.id, user_id=user_id, question=message_text, answer=full_content)
                        )
                        await save_session.commit()
        yield f"data: {json.dumps({'done': True, 'message_id': ''})}\n\n"

    return StreamingResponse(generate(), media_type="text/event-stream")
