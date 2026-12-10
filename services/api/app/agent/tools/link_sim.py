"""链路 BER 仿真复合工具：在后端一次跑完 调制→加噪→解调→误码率。

避免大数组经过 LLM 上下文（超过数据区阈值后 LLM 无法再转格式），
支持任意规模比特数，只把摘要结果返回给模型。
"""
from __future__ import annotations

import json
import random
from typing import Any

from app.agent.tools.registry import Tool, ToolContext, ToolRegistry
from app.config import settings
from app.services.wireless_tool_runner import load_wireless_catalog, run_tool

SUPPORTED_MODS = ("QPSK", "16QAM", "64QAM", "256QAM", "BPSK")


def _run_spec(catalog, name: str, args: dict) -> dict:
    spec = catalog.get(name)
    if spec is None:
        return {"error": f"无线工具不可用: {name}（请检查 WIRELESS_TOOLS_DIR 部署）"}
    return run_tool(spec, args, settings.wireless_tool_timeout)


async def _link_ber_sim(args: dict[str, Any], ctx: ToolContext) -> dict:
    mod = str(args.get("mod") or "QPSK").upper()
    if mod not in SUPPORTED_MODS:
        return {"error": f"不支持的调制 {mod}，可选：{', '.join(SUPPORTED_MODS)}"}
    try:
        n_bits = int(args.get("n_bits") or 64)
        snr_db = float(args.get("snr_db") if args.get("snr_db") is not None else 10)
        seed = int(args.get("seed") or 1)
    except (TypeError, ValueError):
        return {"error": "n_bits/snr_db/seed 必须是数字"}
    if not 1 <= n_bits <= 200_000:
        return {"error": "n_bits 需在 1..200000"}
    bits_per_symbol = {"BPSK": 1, "QPSK": 2, "16QAM": 4, "64QAM": 6, "256QAM": 8}[mod]
    if n_bits % bits_per_symbol:
        return {"error": f"{mod} 要求 n_bits 为 {bits_per_symbol} 的整数倍"}

    # 原始比特：优先用用户给定，否则按 seed 生成
    provided = args.get("bits")
    if provided:
        raw = str(provided).replace(" ", "")
        bits = [int(ch) for ch in raw if ch in "01"] if "," not in raw else [
            int(x) for x in raw.split(",") if x.strip() in {"0", "1"}
        ]
        if len(bits) != n_bits:
            n_bits = len(bits)
            if not n_bits or n_bits % bits_per_symbol:
                return {"error": "提供的 bits 长度不合法"}
    else:
        rng = random.Random(seed)
        bits = [rng.randint(0, 1) for _ in range(n_bits)]

    catalog = load_wireless_catalog()
    if not catalog:
        return {"error": "无线工具目录不可用（部署缺失 packages/wireless_tools 或路径未配置）"}

    bitstr = ",".join(map(str, bits))

    # 1. 调制
    r1 = _run_spec(catalog, "nr_modulation", {"mod": mod, "bits": bitstr})
    if "symbols_real" not in r1:
        return {"step": "modulation", "error": r1.get("error", r1)}

    # 2. 加噪
    signal = json.dumps({"real": r1["symbols_real"], "imag": r1["symbols_imag"]})
    r2 = _run_spec(catalog, "awgn", {"signal": signal, "snr": snr_db, "signal_power": "measured", "seed": seed})
    if "signal_real" not in r2:
        return {"step": "awgn", "error": r2.get("error", r2)}

    # 3. 解调（虚部为负必须用减号，避免 +- 静默截断）
    symbols = "[" + ",".join(
        f"{a:.10g}{b:+.10g}j" for a, b in zip(r2["signal_real"], r2["signal_imag"])
    ) + "]"
    r3 = _run_spec(catalog, "nr_modulation", {"mod": mod, "inverse": True, "symbols": symbols})
    demod_bits = r3.get("bits")
    if not isinstance(demod_bits, list):
        return {"step": "demodulation", "error": r3.get("error", r3)}
    if len(demod_bits) != len(bits):
        return {"step": "demodulation", "error": f"解调比特数 {len(demod_bits)} 与原始 {len(bits)} 不一致"}

    # 4. 误码率
    r4 = _run_spec(catalog, "biterr", {
        "x": "[" + bitstr + "]",
        "y": "[" + ",".join(map(str, demod_bits)) + "]",
    })
    if "num_errors" not in r4:
        return {"step": "biterr", "error": r4.get("error", r4)}

    return {
        "modulation": mod,
        "snr_db": snr_db,
        "n_bits": len(bits),
        "n_symbols": len(r1["symbols_real"]),
        "num_errors": r4["num_errors"],
        "ber": r4["error_ratio"],
        "noise_variance": r2.get("noise_variance"),
        "note": "0 误码时说明当前 SNR 对该调制过高，可降低 snr_db 观察误码。",
    }


def register_link_sim(reg: ToolRegistry) -> None:
    reg.register(
        Tool(
            name="link_ber_sim",
            description=(
                "一次跑完 5G 链路 BER 仿真：调制 → AWGN 加噪 → 解调 → 误码率，"
                "返回调制方式、比特数、误码数、BER。支持任意规模比特（大数组不经过模型上下文）。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "mod": {"type": "string", "enum": list(SUPPORTED_MODS), "description": "调制方式，默认 QPSK"},
                    "n_bits": {"type": "integer", "description": "比特数，默认 64（QPSK 需偶数）"},
                    "snr_db": {"type": "number", "description": "AWGN 信噪比 dB，默认 10"},
                    "seed": {"type": "integer", "description": "随机种子，默认 1"},
                    "bits": {"type": "string", "description": "可选，自定义比特串（逗号分隔或 0101 连续串）"},
                },
                "required": [],
            },
            handler=_link_ber_sim,
        )
    )
