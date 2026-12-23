"""产出文件工具：把代码 / 日志 / 报告等文本产物保存为用户文件。"""
from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from app.agent.tools.registry import Tool, ToolContext, ToolRegistry
from app.config import settings
from app.database import async_session
from app.models.file import File

ALLOWED_EXTENSIONS = {
    ".txt", ".md", ".csv", ".json", ".log", ".py", ".js", ".html", ".css",
    ".yaml", ".yml", ".sh", ".tex", ".sql",
}
CONTENT_TYPES = {
    ".md": "text/markdown",
    ".csv": "text/csv",
    ".json": "application/json",
    ".html": "text/html",
    ".py": "text/x-python",
    ".js": "text/javascript",
    ".yaml": "text/yaml",
    ".yml": "text/yaml",
}
MAX_BYTES = 300_000


def _clean_filename(raw: str) -> str:
    name = Path(raw.replace("\\", "/")).name.strip()
    name = name.replace("..", "").replace("/", "").strip()
    if not name:
        name = "artifact.md"
    if not Path(name).suffix:
        name += ".md"
    return name[:120]


async def _save_artifact(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    raw_name = str(args.get("filename") or "").strip()
    if not raw_name:
        return {"error": "缺少 filename"}
    filename = _clean_filename(raw_name)
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        return {"error": f"不支持的文件类型 {ext}，允许：{', '.join(sorted(ALLOWED_EXTENSIONS))}"}

    content = args.get("content")
    if not isinstance(content, str) or not content.strip():
        return {"error": "content 不能为空"}
    data = content.encode("utf-8")
    if len(data) > MAX_BYTES:
        return {"error": f"内容过大（{len(data)} 字节），上限 {MAX_BYTES} 字节"}

    upload_dir = Path(settings.upload_dir) / ctx.user_id
    try:
        upload_dir.mkdir(parents=True, exist_ok=True)
        file_id = str(uuid.uuid4())
        storage = upload_dir / f"{file_id}_{filename}"
        storage.write_bytes(data)
        async with async_session() as db:
            db.add(
                File(
                    id=file_id,
                    user_id=ctx.user_id,
                    filename=filename,
                    size=len(data),
                    content_type=CONTENT_TYPES.get(ext, "text/plain; charset=utf-8"),
                    storage_path=str(storage),
                )
            )
            await db.commit()
    except Exception as exc:  # noqa: BLE001
        return {"error": f"保存文件失败: {exc}"}

    return {
        "ok": True,
        "file_id": file_id,
        "filename": filename,
        "size": len(data),
        "download_url": f"/api/files/{file_id}/download",
        "note": "文件已保存，用户可在文件列表下载。",
    }


def register_artifacts(reg: ToolRegistry) -> None:
    reg.register(
        Tool(
            name="save_artifact",
            description=(
                "把代码、日志或报告等文本保存为用户文件（可在文件列表下载）。"
                "适用于工作模式交付产物。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "filename": {"type": "string", "description": "文件名（如 report.md / sim.py / run.log）"},
                    "content": {"type": "string", "description": "文本内容（≤300KB）"},
                },
                "required": ["filename", "content"],
            },
            handler=_save_artifact,
        )
    )
