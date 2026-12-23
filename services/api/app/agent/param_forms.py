"""缺参数时的参数表单定义与检测（前端据此弹出填写界面）。"""
from __future__ import annotations

import re

PARAM_FORMS: dict[str, dict] = {
    "nr-link-simulation": {
        "skill": "nr-link-simulation",
        "title": "5G 链路仿真实验 · 填写参数",
        "hint": "填写后将运行：调制 → AWGN 加噪 → 解调 → 误码率。",
        "submit_prefix": "5G链路仿真实验：",
        "fields": [
            {
                "name": "mod",
                "label": "调制方式",
                "type": "select",
                "options": ["BPSK", "QPSK", "16QAM", "64QAM", "256QAM"],
                "default": "QPSK",
                "required": True,
            },
            {"name": "snr_db", "label": "SNR（dB）", "type": "number", "placeholder": "例如 10", "required": True},
            {
                "name": "n_bits",
                "label": "比特数",
                "type": "integer",
                "placeholder": "例如 1000（QPSK 需为偶数）",
                "required": True,
            },
            {"name": "seed", "label": "随机种子", "type": "integer", "placeholder": "默认 1", "required": False},
        ],
    },
    "wireless-link-experiment": {
        "skill": "wireless-link-experiment",
        "title": "无线链路评估与优化实验 · 填写参数",
        "hint": "填写后将运行：算容量 → 诊断 → 优化 MCS/TBS → 闭环校验。",
        "submit_prefix": "无线链路评估实验：",
        "fields": [
            {"name": "snr_db", "label": "SNR（dB）", "type": "number", "placeholder": "例如 15", "required": True},
            {
                "name": "bandwidth_mhz",
                "label": "带宽（MHz）",
                "type": "number",
                "placeholder": "例如 10",
                "required": True,
            },
            {"name": "nprb", "label": "PRB 数", "type": "integer", "placeholder": "例如 25", "required": True},
            {"name": "nlayers", "label": "层数", "type": "integer", "placeholder": "默认 1", "required": False},
            {"name": "margin_db", "label": "链路余量（dB）", "type": "number", "placeholder": "默认 2", "required": False},
        ],
    },
    "nr-tbs-mcs": {
        "skill": "nr-tbs-mcs",
        "title": "5G TBS / MCS 查表 · 填写参数",
        "hint": "填写后将计算传输块大小（TBS）。",
        "submit_prefix": "5G TBS/MCS 查询：",
        "fields": [
            {
                "name": "modulation",
                "label": "调制方式",
                "type": "select",
                "options": ["QPSK", "16QAM", "64QAM", "256QAM"],
                "default": "QPSK",
                "required": True,
            },
            {"name": "nlayers", "label": "层数", "type": "integer", "placeholder": "例如 1", "required": True},
            {"name": "nprb", "label": "PRB 数", "type": "integer", "placeholder": "例如 25", "required": True},
            {
                "name": "nre_per_prb",
                "label": "每 PRB 的 RE 数",
                "type": "integer",
                "placeholder": "常用 144",
                "required": True,
            },
            {"name": "tcr", "label": "目标码率 tcr（0~1）", "type": "number", "placeholder": "例如 0.5", "required": True},
        ],
    },
}

# 消息里出现这些词/数字说明用户已经给了参数，不再弹表单
_PARAM_HINT_RE = re.compile(r"(?i)(db|snr|比特|prb|qpsk|bpsk|qam|层|码率|带宽|mhz|tcr|seed|种子)")


def _has_param_values(text: str) -> bool:
    cleaned = re.sub(r"(?i)5\s*g", "", text or "")
    if re.search(r"\d", cleaned):
        return True
    return bool(_PARAM_HINT_RE.search(text or ""))


def detect_missing_param_form(text: str) -> dict | None:
    """用户请求了实验/仿真但没给参数时，返回对应的表单定义；否则返回 None。"""
    from app.agent.skills import skill_library

    matched = skill_library.match(text)
    for skill in matched:
        form = PARAM_FORMS.get(skill.name)
        if form is None:
            continue
        if _has_param_values(text):
            continue
        return {
            "skill": form["skill"],
            "title": form["title"],
            "hint": form["hint"],
            "submit_prefix": form["submit_prefix"],
            "fields": form["fields"],
        }
    return None
