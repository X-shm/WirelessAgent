"""Agent 编排层单测：工具解析 / 系统提示 / 记忆读写 / 编排循环（mock OpenClaw）。"""
import asyncio

import pytest

import app.models  # noqa: F401 确保全部模型注册进 Base.metadata
from app.agent.orchestrator import (
    _build_system_prompt,
    _extract_tool_calls,
    run_agent,
)
from app.agent.memory import memory_store
from app.agent.tools import build_default_registry
from app.database import engine
from app.models.base import Base


@pytest.fixture(scope="module", autouse=True)
def _create_tables():
    async def _create():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_create())
    yield


def test_extract_single_tool_call():
    content = 'x\n<tool_call>\n{"name": "rag_search", "args": {"q": "MIMO"}}\n</tool_call>\ny'
    assert _extract_tool_calls(content) == [{"name": "rag_search", "args": {"q": "MIMO"}}]


def test_extract_multiple_and_malformed():
    content = (
        '<tool_call>\n{"name":"a","args":{}}\n</tool_call>'
        '<tool_call>\n{"name":"b","args":{"x":1}}\n</tool_call>'
    )
    assert [c["name"] for c in _extract_tool_calls(content)] == ["a", "b"]

    assert _extract_tool_calls("no tool call") == []
    assert _extract_tool_calls("<tool_call>\n{not json\n</tool_call>") == []


def test_system_prompt_includes_tools_and_memory():
    sp = _build_system_prompt(build_default_registry(), "- 研究方向: 5G NR")
    assert "rag_search" in sp
    assert "save_memory" in sp
    assert "5G NR" in sp


def test_skill_match_zero_param_request():
    from app.agent.skills import skill_library

    matched = [s.name for s in skill_library.match("做一个5G链路仿真实验")]
    assert "nr-link-simulation" in matched
    assert "nr-tbs-mcs" in [s.name for s in skill_library.match("算一下 TBS 和 MCS")]
    assert skill_library.match("你好呀") == []


def test_link_simulation_template_asks_user_for_params():
    from app.agent.skills import skill_library

    body = skill_library.get("nr-link-simulation").body
    assert "请用户填写参数" in body
    assert "不要自行套用默认值" in body
    assert "以上为默认参数" not in body


def test_prompt_forbids_native_function_calling():
    sp = _build_system_prompt(build_default_registry(), "", injected_skills="## 技能：x\n步骤")
    assert "不具备任何「函数调用" in sp
    assert "isn't available" in sp
    assert "已加载的技能" in sp


def test_run_agent_retries_after_fake_tool_failure(monkeypatch):
    from app.services.openclaw_client import openclaw

    rounds = {"n": 0}

    async def fake_chat(messages, system_prompt=None, user_id=None, **kwargs):
        rounds["n"] += 1
        if rounds["n"] == 1:
            return {"choices": [{"message": {"content":
                'I can\'t use the tool "use_skill" here because it isn\'t available.'}}]}
        if rounds["n"] == 2:
            return {"choices": [{"message": {"content":
                '<tool_call>\n{"name":"project_list","args":{}}\n</tool_call>'}}]}
        return {"choices": [{"message": {"content": "重试后完成"}}]}

    monkeypatch.setattr(openclaw, "chat", fake_chat)

    async def _run():
        return await run_agent("u_agent_test", "s_agent_test", [{"role": "user", "content": "x"}], mode="work")

    res = asyncio.run(_run())
    assert res.answer == "重试后完成"
    assert rounds["n"] == 3
    assert res.tool_calls[0]["name"] == "project_list"


def test_run_agent_falls_back_when_gateway_fails(monkeypatch):
    """网关返回 'Agent couldn't generate a response' 时降级为普通回答，不把报错抛给用户。"""
    from app.services.openclaw_client import openclaw

    rounds = {"n": 0, "prompts": []}

    async def fake_chat(messages, system_prompt=None, user_id=None, **kwargs):
        rounds["n"] += 1
        rounds["prompts"].append(system_prompt or "")
        if rounds["n"] == 1:
            return {"choices": [{"message": {"content":
                "Agent couldn't generate a response. Note: some tool actions may have already been executed "
                "— please verify before retrying."}}]}
        return {"choices": [{"message": {"content": "降级后的正常回答"}}]}

    monkeypatch.setattr(openclaw, "chat", fake_chat)

    async def _run():
        return await run_agent("u_agent_test", "s_agent_test", [{"role": "user", "content": "做一个5G链路仿真实验"}], mode="work")

    res = asyncio.run(_run())
    assert res.answer == "降级后的正常回答"
    assert rounds["n"] == 2
    # 降级请求使用最小提示词（不含工具清单/技能正文）
    fallback_prompt = rounds["prompts"][1]
    assert len(fallback_prompt) < 200
    assert "工具清单" not in fallback_prompt


def test_prompt_is_compact_without_schema():
    sp = _build_system_prompt(build_default_registry(), "", injected_skills="技能正文")
    assert "参数 schema" not in sp
    assert len(sp) < 5000


def test_memory_store_roundtrip():
    async def _run():
        await memory_store.add("u_agent_test", "研究方向", "5G NR", importance=5)
        mems = await memory_store.list("u_agent_test", top_k=10)
        assert any(m["key"] == "研究方向" and m["content"] == "5G NR" for m in mems)
        assert memory_store.to_prompt(mems) != ""

    asyncio.run(_run())


def test_run_agent_tool_loop(monkeypatch):
    from app.services.openclaw_client import openclaw

    rounds = {"n": 0}

    async def fake_chat(messages, system_prompt=None, user_id=None, **kwargs):
        rounds["n"] += 1
        if rounds["n"] == 1:
            return {"choices": [{"message": {"content": '<tool_call>\n{"name":"project_list","args":{}}\n</tool_call>'}}]}
        return {"choices": [{"message": {"content": "你有 0 个项目。"}}]}

    monkeypatch.setattr(openclaw, "chat", fake_chat)

    async def _run():
        return await run_agent("u_agent_test", "s_agent_test", [{"role": "user", "content": "列出项目"}])

    res = asyncio.run(_run())
    assert res.answer == "你有 0 个项目。"
    assert rounds["n"] == 2
    assert len(res.tool_calls) == 1
    assert res.tool_calls[0]["name"] == "project_list"
    assert res.tool_calls[0]["result"] == {"projects": []}


def test_run_agent_unknown_tool(monkeypatch):
    from app.services.openclaw_client import openclaw

    async def fake_chat(messages, system_prompt=None, user_id=None, **kwargs):
        return {"choices": [{"message": {"content": '<tool_call>\n{"name":"nope","args":{}}\n</tool_call>'}}]}

    monkeypatch.setattr(openclaw, "chat", fake_chat)

    async def _run():
        return await run_agent("u_agent_test", "s_agent_test", [{"role": "user", "content": "x"}])

    res = asyncio.run(_run())
    assert res.tool_calls, "应该记录了工具调用轨迹"
    assert res.tool_calls[0]["result"] == {"error": "未知工具 nope"}


def test_annotations_evaluate_on_py311():
    """回归：类内方法名 list 会遮蔽内置 list，Python 3.11 导入时注解求值即崩。

    本机 3.14 延迟求值会掩盖该问题，故用 get_type_hints 强制求值来复现。
    """
    import typing

    from app.agent.memory import MemoryStore
    from app.agent.skills import SkillLibrary

    for cls in (MemoryStore, SkillLibrary):
        for name, fn in vars(cls).items():
            if callable(fn):
                typing.get_type_hints(fn)  # 抛异常即失败


def test_parse_skill_md_frontmatter():
    from app.agent.skills import _parse_skill_md

    text = (
        "---\n"
        "name: demo\n"
        "description: |\n"
        "  第一行\n"
        "  第二行\n"
        "user-invocable: true\n"
        "---\n"
        "\n"
        "正文内容"
    )
    meta, body = _parse_skill_md(text)
    assert meta["name"] == "demo"
    assert meta["description"] == "第一行\n第二行"
    assert meta["user-invocable"] == "true"
    assert body == "正文内容"


def test_skill_library_directory_prompt():
    from app.agent.skills import skill_library

    directory = skill_library.directory_prompt()
    assert "wireless-problem-solving" in directory
    assert "answer-format" in directory


def test_use_skill_hit_and_miss():
    from app.agent.tools.registry import ToolContext

    async def _run():
        reg = build_default_registry()
        ctx = ToolContext(user_id="u_agent_test")
        tool = reg.get("use_skill")
        assert tool is not None

        hit = await tool.handler({"name": "answer-format"}, ctx)
        assert hit["name"] == "answer-format"
        assert "回答格式规范" in hit["content"]

        miss = await tool.handler({"name": "nope"}, ctx)
        assert "未知技能" in miss["error"]

    asyncio.run(_run())


def test_run_agent_system_prompt_has_skills(monkeypatch):
    from app.services.openclaw_client import openclaw

    seen = {}

    async def fake_chat(messages, system_prompt=None, user_id=None, **kwargs):
        seen["sp"] = system_prompt
        return {"choices": [{"message": {"content": "你好"}}]}

    monkeypatch.setattr(openclaw, "chat", fake_chat)

    async def _run():
        return await run_agent("u_agent_test", "s_agent_test", [{"role": "user", "content": "hi"}])

    asyncio.run(_run())
    assert "可用技能" in seen["sp"]
    assert "wireless-problem-solving" in seen["sp"]
    assert "use_skill" in seen["sp"]
    # 缺参数时先询问用户填写，不自行套用默认参数
    assert "先向用户询问需要填写的参数" in seen["sp"]
    assert "不要自行套用默认参数" in seen["sp"]


def test_run_agent_model_fallback(monkeypatch):
    from app.services.openclaw_client import openclaw
    from app.config import settings

    pool = [
        {"name": "kimi", "base_url": "http://a/v1", "api_key": "", "model": "m-kimi",
         "tags": ["default", "talk"], "priority": 0},
        {"name": "backup", "base_url": "http://b/v1", "api_key": "", "model": "m-backup",
         "tags": ["talk"], "priority": 1},
    ]
    monkeypatch.setattr(settings, "model_pool", pool)

    calls = {"n": 0, "models": []}

    async def fake_chat(messages, system_prompt=None, user_id=None, model=None, **kwargs):
        calls["n"] += 1
        calls["models"].append(model)
        if calls["n"] == 1:
            raise RuntimeError("primary down")
        return {"choices": [{"message": {"content": "备用模型回答"}}]}

    monkeypatch.setattr(openclaw, "chat", fake_chat)

    async def _run():
        return await run_agent("u_agent_test", "s_agent_test", [{"role": "user", "content": "hi"}], mode="talk")

    res = asyncio.run(_run())
    assert res.answer == "备用模型回答"
    assert calls["n"] == 2
    assert calls["models"] == ["m-kimi", "m-backup"]


def test_run_agent_stream_events(monkeypatch):
    from app.agent.orchestrator import run_agent_stream
    from app.services.openclaw_client import openclaw

    rounds = {"n": 0}

    async def fake_chat(messages, system_prompt=None, user_id=None, **kwargs):
        rounds["n"] += 1
        if rounds["n"] == 1:
            return {"choices": [{"message": {"content": '<tool_call>\n{"name":"project_list","args":{}}\n</tool_call>'}}]}
        return {"choices": [{"message": {"content": "完成"}}]}

    monkeypatch.setattr(openclaw, "chat", fake_chat)

    async def _run():
        events = []
        async for ev in run_agent_stream("u_agent_test", "s_agent_test", [{"role": "user", "content": "x"}], mode="work"):
            events.append(ev)
        return events

    events = asyncio.run(_run())
    kinds = [e["event"] for e in events]
    assert kinds == ["tool_start", "tool_end", "answer"]
    assert events[0]["name"] == "project_list"
    assert events[1]["ok"] is True
    assert events[-1]["text"] == "完成"


def test_run_agent_wireless_tool(monkeypatch):
    from app.services.openclaw_client import openclaw

    rounds = {"n": 0}

    async def fake_chat(messages, system_prompt=None, user_id=None, **kwargs):
        rounds["n"] += 1
        if rounds["n"] == 1:
            return {"choices": [{"message": {"content": '<tool_call>\n{"name":"nr_modulation","args":{"mod":"QPSK","bits":"1,1,0,1"}}\n</tool_call>'}}]}
        return {"choices": [{"message": {"content": "调制完成。"}}]}

    monkeypatch.setattr(openclaw, "chat", fake_chat)

    async def _run():
        return await run_agent("u_agent_test", "s_agent_test", [{"role": "user", "content": "把 1,1,0,1 做 QPSK 调制"}], mode="work")

    res = asyncio.run(_run())
    assert res.answer == "调制完成。"
    assert res.tool_calls[0]["name"] == "nr_modulation"
    assert res.tool_calls[0]["result"]["modulation"] == "QPSK"


def test_run_agent_data_ref(monkeypatch):
    import json

    from app.services.openclaw_client import openclaw

    rounds = {"n": 0}

    # 1000 个元素的加噪，输出 signal_real/imag 各 1000 个，序列化后远超阈值
    signal = "[" + ",".join(["1"] * 1000) + "]"
    tool_call = {"name": "awgn", "args": {"signal": signal, "snr": 10, "seed": 1}}

    async def fake_chat(messages, system_prompt=None, user_id=None, **kwargs):
        rounds["n"] += 1
        if rounds["n"] == 1:
            content = "<tool_call>\n" + json.dumps(tool_call) + "\n</tool_call>"
            return {"choices": [{"message": {"content": content}}]}
        return {"choices": [{"message": {"content": "加噪完成。"}}]}

    monkeypatch.setattr(openclaw, "chat", fake_chat)

    async def _run():
        return await run_agent("u_agent_test", "s_agent_test", [{"role": "user", "content": "给 1000 个 1 加噪"}], mode="work")

    res = asyncio.run(_run())
    assert res.answer == "加噪完成。"
    assert res.tool_calls[0]["name"] == "awgn"
    # 大结果应存数据区，返回 $data_ref 引用而非完整数组
    assert "$data_ref" in res.tool_calls[0]["result"]
