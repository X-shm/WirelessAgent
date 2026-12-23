"""Code Workflow Atlas 工具单测：manifest 校验 + HTML 生成 + 文件落库。"""
import asyncio
from pathlib import Path

import pytest

import app.models  # noqa: F401 确保全部模型注册进 Base.metadata
from app.agent.tools.atlas import _code_workflow_atlas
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


MANIFEST = {
    "version": 1,
    "title": "Demo Pipeline",
    "baseline": "test fixture",
    "phases": [
        {"id": "p1", "label": "Read", "nodes": ["n1"]},
        {"id": "p2", "label": "Return", "nodes": ["n2"]},
    ],
    "nodes": [
        {"id": "n1", "title": "Read input", "kind": "program", "summary": "读取并校验输入", "sourceIds": ["s1"]},
        {"id": "n2", "title": "Return output", "kind": "program", "summary": "返回结果", "sourceIds": ["s1"]},
    ],
    "edges": [{"from": "n1", "to": "n2", "label": "processed"}],
    "sources": [
        {
            "id": "s1",
            "text": "def run(x):\n    y = x + 1\n    return y",
            "start": 1,
            "annotations": [{"line": 2, "text": "核心计算"}],
        }
    ],
}


def test_atlas_generates_html_and_file(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    monkeypatch.setattr(settings, "agent_data_dir", str(tmp_path / "data"))

    res = asyncio.run(_code_workflow_atlas({"manifest": MANIFEST}, ToolContext(user_id="u_atlas_test")))
    assert res.get("ok") is True, res
    assert res["file_id"]
    assert res["filename"] == "workflow-atlas-Demo-Pipeline.html"
    assert res["download_url"].endswith(res["file_id"] + "/download")
    assert res["nodes"] == 2

    stored = tmp_path / "uploads" / "u_atlas_test" / f"{res['file_id']}_{res['filename']}"
    assert stored.is_file()
    html = stored.read_text(encoding="utf-8")
    assert "<html" in html.lower()
    assert "Demo Pipeline" in html


def test_atlas_accepts_json_string_manifest(monkeypatch, tmp_path):
    import json

    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    monkeypatch.setattr(settings, "agent_data_dir", str(tmp_path / "data"))
    res = asyncio.run(
        _code_workflow_atlas({"manifest": json.dumps(MANIFEST, ensure_ascii=False)}, ToolContext(user_id="u2"))
    )
    assert res.get("ok") is True, res


def test_atlas_rejects_invalid_manifest(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    monkeypatch.setattr(settings, "agent_data_dir", str(tmp_path / "data"))
    bad = {"version": 1, "title": "x"}  # 缺 baseline/phases/nodes/sources
    res = asyncio.run(_code_workflow_atlas({"manifest": bad}, ToolContext(user_id="u3")))
    assert "error" in res


def test_atlas_rejects_non_object_manifest():
    res = asyncio.run(_code_workflow_atlas({"manifest": "not-json"}, ToolContext(user_id="u")))
    assert "error" in res


def test_atlas_registered_and_skill_loaded():
    from app.agent.skills import skill_library
    from app.agent.tools import build_default_registry

    reg = build_default_registry()
    assert reg.get("code_workflow_atlas") is not None
    assert "code-workflow-atlas" in skill_library.names()
    matched = [s.name for s in skill_library.match("帮我把这个项目做代码解析，生成工作流图")]
    assert "code-workflow-atlas" in matched
