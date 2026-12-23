"""Code Workflow Atlas 工具：按 manifest 生成可点击的 HTML 工作流图，并保存为用户文件。"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

from app.agent.tools.registry import Tool, ToolContext, ToolRegistry
from app.config import settings
from app.database import async_session
from app.models.file import File

_ATLAS_SKILL = "code-workflow-atlas"
_BUILD_TIMEOUT = 60
_MAX_MANIFEST_CHARS = 200_000


def _atlas_dir() -> Path:
    return Path(settings.agent_skills_dir) / _ATLAS_SKILL


def _run_build(manifest: dict, run_dir: Path) -> tuple[bool, dict]:
    """同步执行 build_atlas.py，返回 (ok, info)。"""
    script = _atlas_dir() / "scripts" / "build_atlas.py"
    if not script.is_file():
        return False, {"error": "code-workflow-atlas 技能脚本缺失（检查部署的 skills 目录）"}
    manifest_path = run_dir / "workflow.json"
    output_path = run_dir / "atlas.html"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    try:
        proc = subprocess.run(
            [
                sys.executable,
                str(script),
                "--manifest", str(manifest_path),
                "--repo", str(run_dir),
                "--output", str(output_path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_BUILD_TIMEOUT,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
    except subprocess.TimeoutExpired:
        return False, {"error": f"生成超时（>{_BUILD_TIMEOUT}s）"}
    except OSError as exc:
        return False, {"error": f"无法启动生成脚本: {exc}"}

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        detail = re.sub(r"^Atlas build failed:\s*", "", detail)
        return False, {"error": f"manifest 校验/生成失败: {detail[:500] or '未知错误'}"}
    if not output_path.is_file():
        return False, {"error": "生成脚本未产出 HTML"}
    info: dict = {}
    for line in reversed((proc.stdout or "").splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                info = json.loads(line)
                break
            except json.JSONDecodeError:
                continue
    return True, info


async def _code_workflow_atlas(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    manifest = args.get("manifest")
    if isinstance(manifest, str):
        try:
            manifest = json.loads(manifest)
        except json.JSONDecodeError as exc:
            return {"error": f"manifest 不是合法 JSON: {exc}"}
    if not isinstance(manifest, dict):
        return {"error": "manifest 必须是 JSON 对象"}
    if len(json.dumps(manifest, ensure_ascii=False)) > _MAX_MANIFEST_CHARS:
        return {"error": "manifest 过大（>200KB）"}

    run_dir = Path(settings.agent_data_dir) / "atlas" / uuid.uuid4().hex[:12]
    try:
        run_dir.mkdir(parents=True, exist_ok=True)
        ok, info = await asyncio.to_thread(_run_build, manifest, run_dir)
    except OSError as exc:
        return {"error": f"创建运行目录失败: {exc}"}
    if not ok:
        return info

    title = str(manifest.get("title") or "workflow")
    slug = re.sub(r"[^A-Za-z0-9_-]+", "-", title).strip("-")[:40] or "workflow"
    filename = f"workflow-atlas-{slug}.html"

    upload_dir = Path(settings.upload_dir) / ctx.user_id
    upload_dir.mkdir(parents=True, exist_ok=True)
    file_id = str(uuid.uuid4())
    storage = upload_dir / f"{file_id}_{filename}"
    try:
        shutil.copyfile(run_dir / "atlas.html", storage)
        size = storage.stat().st_size
        async with async_session() as db:
            db.add(
                File(
                    id=file_id,
                    user_id=ctx.user_id,
                    filename=filename,
                    size=size,
                    content_type="text/html",
                    storage_path=str(storage),
                )
            )
            await db.commit()
    except Exception as exc:  # noqa: BLE001
        return {"error": f"保存生成的 HTML 失败: {exc}"}

    return {
        "ok": True,
        "file_id": file_id,
        "filename": filename,
        "size": size,
        "download_url": f"/api/files/{file_id}/download",
        "nodes": info.get("nodes"),
        "sources": info.get("sources"),
        "bytes": info.get("bytes"),
        "note": "已生成自包含 HTML 工作流图，用户可在文件列表下载后双击打开。",
    }


def register_atlas(reg: ToolRegistry) -> None:
    reg.register(
        Tool(
            name="code_workflow_atlas",
            description=(
                "根据 manifest 生成可点击的 HTML 代码工作流图（项目拆解/代码解析），"
                "返回生成的文件（可在文件列表下载打开）。manifest 的 sources 必须用 text 文本摘录。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "manifest": {
                        "type": "object",
                        "description": (
                            "Atlas manifest：{version:1, title, baseline, phases:[{id,label,nodes}], "
                            "nodes:[{id,title,kind,summary,inputs,outputs,steps,sourceIds,...}], "
                            "edges:[{from,to,label?}], sources:[{id,text,start?,annotations?}], prompts?:[]}"
                        ),
                    },
                },
                "required": ["manifest"],
            },
            handler=_code_workflow_atlas,
        )
    )
