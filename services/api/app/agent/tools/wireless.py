"""无线工具池：211 个工具的分组摘要 + search_tool 检索 + use_tool 取参数。"""
from __future__ import annotations

from typing import Any

from app.services.wireless_tool_runner import WirelessToolSpec, load_wireless_catalog

# 分组摘要里展示的常用工具（模型最常直接调用的）
COMMON_TOOLS = (
    "nr_modulation", "nr_tbs", "nr_ldpc", "nr_ofdm", "nr_waveform_io",
    "awgn", "biterr", "ber_awgn", "fading_channel", "convert_snr",
    "link_capacity", "radio_link_diagnosis", "link_adaptation_optimizer", "closed_loop_validator",
)

_pool: dict[str, WirelessToolSpec] | None = None


def _ensure_loaded() -> dict[str, WirelessToolSpec]:
    global _pool
    if _pool is None:
        _pool = load_wireless_catalog()
    return _pool


def get_wireless_spec(name: str) -> WirelessToolSpec | None:
    return _ensure_loaded().get(name)


def wireless_names() -> list[str]:
    return list(_ensure_loaded().keys())


def _group_summary(pool: dict[str, WirelessToolSpec]) -> list[str]:
    groups: dict[str, list[str]] = {}
    for spec in pool.values():
        groups.setdefault(spec.product or "其他", []).append(spec.name)
    lines: list[str] = []
    for product, names in groups.items():
        prefixes = sorted({n.split("_")[0] for n in names})
        shown = "/".join(prefixes[:5]) + ("/…" if len(prefixes) > 5 else "")
        lines.append(f"- {product}（{len(names)} 个，如 {shown}_*）")
    return lines


def wireless_directory_prompt() -> str:
    """分组摘要（保持提示词精简）：产品分组 + 常用工具 + 检索指引。"""
    pool = _ensure_loaded()
    if not pool:
        return ""
    parts = ["可用无线工具（共 %d 个，按产品分组）：" % len(pool)]
    parts.extend(_group_summary(pool))
    common = [n for n in COMMON_TOOLS if n in pool]
    if common:
        parts.append("常用工具：" + ", ".join(common))
    parts.append(
        "需要其他工具时：先调用 search_tool 用关键词（如 ble/ldpc/ofdm/tbs）检索工具名，"
        "再调用 use_tool 获取该工具的完整参数说明，然后正常调用该工具。"
    )
    return "\n".join(parts)


async def _use_tool(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """按需返回某个无线工具的完整参数 schema。"""
    name = (args.get("name") or "").strip()
    if not name:
        return {"error": "缺少工具名 name"}
    spec = get_wireless_spec(name)
    if spec is None:
        return {"error": f"未知无线工具 {name}；可先调用 search_tool 检索"}
    result = {
        "name": spec.name,
        "product": spec.product,
        "status": spec.status,
        "description": spec.description,
        "input_schema": spec.input_schema,
    }
    if spec.status == "partial":
        result["warning"] = "该工具覆盖范围不完整，结果可能只覆盖部分功能，请在回答中说明。"
    return result


async def _search_tool(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """按关键词检索无线工具（名称/描述/产品不区分大小写）。"""
    query = (args.get("query") or "").strip().lower()
    product = (args.get("product") or "").strip().lower()
    try:
        limit = min(max(int(args.get("limit") or 10), 1), 30)
    except (TypeError, ValueError):
        limit = 10

    pool = _ensure_loaded()
    if not pool:
        return {"error": "无线工具目录不可用（检查 WIRELESS_TOOLS_DIR 部署）", "tools": []}

    items = list(pool.values())
    if product:
        items = [s for s in items if product in s.product.lower()]

    def score(spec: WirelessToolSpec) -> int:
        name = spec.name.lower()
        desc = spec.description.lower()
        if query and query in name:
            return 0
        if query and query in desc:
            return 1
        return 2

    if query:
        items = [s for s in items if query in s.name.lower() or query in s.description.lower()]
        items.sort(key=score)
    if not items:
        return {"query": query, "total": 0, "tools": [], "hint": "换个关键词，或调用 search_tool 不带关键词看该产品工具列表"}

    return {
        "query": query,
        "total": len(items),
        "tools": [
            {
                "name": s.name,
                "product": s.product,
                "status": s.status,
                "description": " ".join(s.description.split())[:160],
            }
            for s in items[:limit]
        ],
    }
