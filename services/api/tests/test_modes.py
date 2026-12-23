"""模式区分与交付文件工具单测：Chat Mode / Work Mode 提示词 + save_artifact。"""
import asyncio

import pytest

import app.models  # noqa: F401
from app.agent.tools.artifacts import _save_artifact
from app.agent.tools.registry import ToolContext
from app.config import settings
from app.database import engine
from app.models.base import Base


@pytest.fixture(scope="module", autouse=True)
def _create_tables():
    async def _create():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_create())
    yield


def test_chat_mode_prompt_defines_understanding_discussion_exploration():
    from app.routes.chat import _mode_prompt

    p = _mode_prompt("talk")
    assert "Chat Mode" in p
    assert "理解、讨论和探索" in p
    assert "文字、公式和思路" in p
    assert "不调用工具" in p
    assert "Work Mode" in p


def test_work_mode_prompt_defines_implementation_execution_delivery():
    from app.routes.chat import _mode_prompt

    p = _mode_prompt("work")
    assert "Work Mode" in p
    assert "实现、执行和交付" in p
    assert "操作文件" in p
    assert "运行仿真测试" in p
    assert "代码、日志和报告" in p
    assert "save_artifact" in p


def test_save_artifact_writes_file(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    res = asyncio.run(
        _save_artifact(
            {"filename": "report.md", "content": "# 仿真报告\nBER=0.001"},
            ToolContext(user_id="u_artifact_test"),
        )
    )
    assert res.get("ok") is True, res
    assert res["filename"] == "report.md"
    stored = tmp_path / "uploads" / "u_artifact_test" / f"{res['file_id']}_report.md"
    assert stored.is_file()
    assert "仿真报告" in stored.read_text(encoding="utf-8")


def test_save_artifact_rejects_bad_inputs(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    ctx = ToolContext(user_id="u2")
    bad_ext = asyncio.run(_save_artifact({"filename": "x.exe", "content": "x"}, ctx))
    assert "不支持的文件类型" in bad_ext["error"]
    empty = asyncio.run(_save_artifact({"filename": "a.md", "content": "  "}, ctx))
    assert "不能为空" in empty["error"]
    no_name = asyncio.run(_save_artifact({"filename": "", "content": "x"}, ctx))
    assert "filename" in no_name["error"]


def test_save_artifact_sanitizes_path(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    res = asyncio.run(
        _save_artifact({"filename": "../../evil.md", "content": "x"}, ToolContext(user_id="u3"))
    )
    assert res["filename"] == "evil.md"


def test_save_artifact_registered():
    from app.agent.tools import build_default_registry

    assert build_default_registry().get("save_artifact") is not None
