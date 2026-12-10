"""Agent 编排器：组装上下文 + 工具循环 + 事件流 + 返回最终答案。"""
import asyncio
import json
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import AsyncIterator

from app.agent.memory import memory_store
from app.agent.skills import skill_library
from app.agent.tools import build_default_registry
from app.agent.tools.registry import ToolContext, ToolRegistry
from app.agent.tools.wireless import get_wireless_spec, wireless_directory_prompt
from app.config import settings
from app.services.openclaw_client import openclaw
from app.services.model_router import ModelSpec, model_router
from app.services.wireless_tool_runner import run_tool

TOOL_CALL_RE = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.DOTALL)
# 工具结果 JSON 超过该长度时存数据区并返回 $data_ref 引用，避免大数组塞进 LLM 上下文
DATA_THRESHOLD = 4000


@dataclass
class AgentResult:
    answer: str
    tool_calls: list[dict] = field(default_factory=list)


def _build_system_prompt(
    reg: ToolRegistry,
    memory_block: str,
    base_prompt: str | None = None,
    skill_directory: str = "",
    wireless_directory: str = "",
) -> str:
    parts = [base_prompt or settings.wireless_prompt]
    parts.append(
        "\n\n## 可用工具\n"
        "你可以调用以下工具获取信息或执行操作。需要调用时，输出一个 <tool_call> 块，内容是 JSON：\n"
        "<tool_call>\n{\"name\": \"工具名\", \"args\": {参数}}\n</tool_call>\n"
        "一次可输出多个 <tool_call> 块。调用后你会收到 <tool_result>，请基于结果继续，或直接给出最终回答。\n"
        "如果不需要工具，直接正常回答即可，不要输出 <tool_call>。"
    )
    parts.append("\n工具清单：\n" + reg.describe())
    if skill_directory:
        parts.append(
            "\n\n## 可用技能\n"
            + skill_directory
            + "\n需要某技能的详细指令时，调用 use_skill 工具加载其全文并遵循。"
            + "\n**重要**：若用户要做某类实验（如链路仿真、链路评估/优化、习题解答）但没有给出具体参数，"
            + "不要反问，先调用 use_skill 加载对应技能，按其默认参数直接执行并输出结果，最后告知用户可改参数重跑。"
        )
    if wireless_directory:
        parts.append(
            "\n\n## 无线工具（5G NR / LTE / WLAN / 蓝牙 / 通信 / 无线网络）\n"
            + wireless_directory
        )
    if memory_block:
        parts.append("\n\n" + memory_block)
    return "\n".join(parts)


def _extract_tool_calls(content: str) -> list[dict]:
    calls = []
    for m in TOOL_CALL_RE.finditer(content):
        raw = m.group(1).strip()
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and obj.get("name"):
            calls.append({"name": obj["name"], "args": obj.get("args") or {}})
    return calls


def _resolve_refs(args, data_store: dict):
    """递归解析 $ref:key 或 $ref:key.field 引用。

    - `$ref:data_0` → 整个结果（字符串则原样，其余 JSON 序列化）
    - `$ref:data_0.symbols_real` → 取字段后 JSON 序列化，可作下一个工具的大数组入参
    """
    if isinstance(args, dict):
        return {k: _resolve_refs(v, data_store) for k, v in args.items()}
    if isinstance(args, list):
        return [_resolve_refs(v, data_store) for v in args]
    if isinstance(args, str) and args.startswith("$ref:"):
        key, _, field_path = args[len("$ref:"):].partition(".")
        if key not in data_store:
            return args
        value = data_store[key]
        if field_path:
            for part in field_path.split("."):
                if isinstance(value, dict) and part in value:
                    value = value[part]
                elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
                    value = value[int(part)]
                else:
                    return args
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return args


def _spill(data_store: dict, run_dir: Path, result: dict, result_str: str) -> dict:
    """大结果存内存数据区 + 落盘，返回引用摘要。"""
    key = f"data_{len(data_store)}"
    data_store[key] = result
    info: dict = {"$data_ref": key, "size": len(result_str), "preview": result_str[:200]}
    try:
        run_dir.mkdir(parents=True, exist_ok=True)
        path = run_dir / f"{key}.json"
        path.write_text(result_str, encoding="utf-8")
        info["file"] = str(path)
    except OSError:
        pass
    return info


def _last_message(resp: dict) -> str:
    return (resp.get("choices") or [{}])[0].get("message", {}).get("content") or ""


async def _chat_with_fallback(
    messages: list[dict],
    system_prompt: str,
    user_id: str,
    candidates: list[ModelSpec],
) -> dict:
    """按候选顺序调用模型，失败自动降级到下一个；全失败抛最后一个异常。"""
    last_error: Exception | None = None
    for spec in candidates:
        try:
            return await openclaw.chat(
                messages,
                system_prompt=system_prompt,
                user_id=user_id,
                model=spec.model,
                api_base_url=spec.base_url,
                api_key=spec.api_key,
            )
        except Exception as e:  # noqa: BLE001
            last_error = e
    assert last_error is not None
    raise last_error


async def run_agent_stream(
    user_id: str,
    session_id: str,
    messages: list[dict],
    base_system_prompt: str | None = None,
    model: str | None = None,
    api_base_url: str | None = None,
    api_key: str | None = None,
    mode: str = "talk",
    tool: str | None = None,
) -> AsyncIterator[dict]:
    """执行 Agent 编排循环并逐事件产出。

    事件：{"event":"tool_start","name":..} / {"event":"tool_end","name":..,"ok":bool,"summary":str}
    末尾必定产出 {"event":"answer","text":..,"tool_calls":[...]}。
    """
    reg = build_default_registry()
    ctx = ToolContext(user_id=user_id)

    memories = await memory_store.list(user_id, settings.memory_top_k)
    memory_block = memory_store.to_prompt(memories)
    skill_directory = skill_library.directory_prompt()
    wireless_directory = wireless_directory_prompt()
    system_prompt = _build_system_prompt(reg, memory_block, base_system_prompt, skill_directory, wireless_directory)

    tool_calls: list[dict] = []
    data_store: dict = {}
    run_dir = Path(settings.agent_data_dir) / uuid.uuid4().hex[:12]
    candidates = model_router.resolve(mode, tool, model, api_base_url, api_key)

    for _ in range(settings.agent_max_tool_rounds):
        resp = await _chat_with_fallback(messages, system_prompt, session_id, candidates)
        content = _last_message(resp)
        calls = _extract_tool_calls(content)

        if not calls:
            yield {"event": "answer", "text": content, "tool_calls": tool_calls}
            return

        for call in calls:
            name = call["name"]
            raw_args = call.get("args", {}) or {}
            args = _resolve_refs(raw_args, data_store)
            yield {"event": "tool_start", "name": name}
            tool = reg.get(name)
            if tool is not None:
                try:
                    result = await tool.handler(args, ctx)
                except Exception as e:  # noqa: BLE001
                    result = {"error": f"工具执行失败: {e}"}
            else:
                spec = get_wireless_spec(name)
                if spec is not None:
                    try:
                        result = await asyncio.to_thread(
                            run_tool, spec, args, settings.wireless_tool_timeout, run_dir
                        )
                    except Exception as e:  # noqa: BLE001
                        result = {"error": f"工具执行失败: {e}"}
                else:
                    result = {"error": f"未知工具 {name}"}
            ok = not (isinstance(result, dict) and result.get("error"))
            summary = ""
            if isinstance(result, dict):
                if result.get("error"):
                    summary = str(result["error"])[:120]
                else:
                    summary = "完成"
            yield {"event": "tool_end", "name": name, "ok": ok, "summary": summary}
            # 大结果存数据区 + 落盘，返回引用 + 摘要，避免大数组回填 LLM
            result_str = json.dumps(result, ensure_ascii=False)
            if len(result_str) > DATA_THRESHOLD:
                result = _spill(data_store, run_dir, result, result_str)
            tool_calls.append({"name": name, "args": raw_args, "result": result})
            messages.append(
                {"role": "assistant", "content": f"<tool_call>\n{json.dumps(call, ensure_ascii=False)}\n</tool_call>"}
            )
            messages.append(
                {"role": "user", "content": f"<tool_result>\n{json.dumps(result, ensure_ascii=False)}\n</tool_result>"}
            )

    # 达到最大轮次仍要工具：让模型基于已有信息给出回答
    resp = await _chat_with_fallback(messages, system_prompt, session_id, candidates)
    yield {"event": "answer", "text": _last_message(resp), "tool_calls": tool_calls}


async def run_agent(
    user_id: str,
    session_id: str,
    messages: list[dict],
    base_system_prompt: str | None = None,
    model: str | None = None,
    api_base_url: str | None = None,
    api_key: str | None = None,
    mode: str = "talk",
    tool: str | None = None,
) -> AgentResult:
    """执行编排循环并返回最终结果（run_agent_stream 的薄包装）。"""
    answer = ""
    tool_calls: list[dict] = []
    async for event in run_agent_stream(
        user_id,
        session_id,
        messages,
        base_system_prompt=base_system_prompt,
        model=model,
        api_base_url=api_base_url,
        api_key=api_key,
        mode=mode,
        tool=tool,
    ):
        if event.get("event") == "answer":
            answer = event.get("text", "")
            tool_calls = event.get("tool_calls", [])
    return AgentResult(answer=answer, tool_calls=tool_calls)
