"""Chat routes — 工作模式走 Agent 编排层，对话模式走简单薄转发。"""
import json
import re
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db, async_session
from app.models.session import Session
from app.models.message import Message, MessageRole
from app.models.file import File
from app.models.analytics import Analytics
from app.services.file_preview import extract_text
from app.services.rag_service import rag
from app.config import settings
from app.limiter import limiter
from app.agent.orchestrator import run_agent_stream
from app.services.openclaw_client import openclaw
from pydantic import BaseModel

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


def _error_text(error: Exception) -> str:
    message = str(error).lower()
    if "timeout" in message or "timed out" in message:
        return "回复生成超时，请缩短问题或稍后重试"
    if "connection" in message or "refused" in message:
        return "AI 服务暂时不可用，请稍后重试 📡"
    if "401" in message or "unauthorized" in message:
        return "AI 服务认证失败，请检查 Gateway 配置"
    return f"服务异常：{str(error)}"


@router.post("/stream")
@limiter.limit("1/second")
async def chat_stream(req: ChatRequest, request: Request, db: AsyncSession = Depends(get_db)):
    """工作模式经 Agent 编排层（记忆 + 工具 + 技能）生成回复；对话模式简单薄转发。"""
    user_id = request.state.user_id
    session = await _get_session(req.session_id, user_id, db)

    files: list[File] = []
    requested_ids = list(dict.fromkeys(req.file_ids))[:8]
    if requested_ids:
        result = await db.execute(select(File).where(File.id.in_(requested_ids), File.user_id == user_id))
        by_id = {file.id: file for file in result.scalars().all()}
        files = [by_id[file_id] for file_id in requested_ids if file_id in by_id]

    message_text = req.message.strip() or "请阅读并分析我上传的文件。"
    user_content = _tool_marker(req.tool) + _file_marker(files) + message_text
    user_msg = Message(session_id=session.id, role=MessageRole.user, content=user_content)
    db.add(user_msg)
    await db.commit()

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

    mode_prompt = (
        "当前处于工作模式。请根据用户的工程任务、上传资料和已有工具能力给出可执行、严谨的结果。"
        if req.mode == "work"
        else "当前处于交谈模式。请用清晰、自然的方式回答、讲解和讨论。"
    )
    tool_prompt = ""
    search_context = ""
    if req.mode == "work" and req.tool == "search":
        tool_prompt = "\n\n已启用标准检索。请优先依据知识库检索结果回答，并说明来源。"
        try:
            hits = await rag.search(message_text, 5)
            if hits:
                search_context = "\n\n知识库检索结果：\n" + "\n\n".join(
                    f"[{index + 1}] {hit.get('source', 'unknown')}\n{hit.get('content', '')}"
                    for index, hit in enumerate(hits)
                )
        except Exception:
            search_context = "\n\n知识库检索暂不可用，请基于已有知识谨慎回答。"
    elif req.mode == "work" and req.tool == "homework":
        tool_prompt = "\n\n已启用习题解答。请先识别题目条件，再分步骤推导，最后给出结论并检查结果。"
    system_prompt = settings.wireless_prompt + "\n\n" + mode_prompt + tool_prompt + search_context + _build_file_context(files)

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

        if full_content:
            async with async_session() as save_session:
                save_session.add(Message(session_id=session.id, role=MessageRole.assistant, content=full_content))
                save_session.add(
                    Analytics(session_id=session.id, user_id=user_id, question=message_text, answer=full_content)
                )
                await save_session.commit()
        yield f"data: {json.dumps({'done': True, 'message_id': ''})}\n\n"

    return StreamingResponse(generate(), media_type="text/event-stream")
