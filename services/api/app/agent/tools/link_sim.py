"""链路 BER 仿真复合工具：在后端一次跑完 调制→加噪→解调→误码率（含批量曲线）。

避免大数组经过 LLM 上下文（超过数据区阈值后 LLM 无法再转格式），
支持任意规模比特数，只把摘要结果返回给模型。
"""
from __future__ import annotations

import csv
import importlib.util
import json
import random
import sys
import uuid
from pathlib import Path
from typing import Any

from app.agent.tools.registry import Tool, ToolContext, ToolRegistry
from app.config import settings
from app.services.wireless_tool_runner import load_wireless_catalog, run_tool

SUPPORTED_MODS = ("QPSK", "16QAM", "64QAM", "256QAM", "BPSK")
BITS_PER_SYMBOL = {"BPSK": 1, "QPSK": 2, "16QAM": 4, "64QAM": 6, "256QAM": 8}


_MODULES: dict[str, Any] = {}


def _tool_module(name: str):
    """按需导入无线工具模块（进程内调用，避开命令行长度限制）。"""
    if name in _MODULES:
        return _MODULES[name]
    path = Path(settings.wireless_tools_dir) / "tools" / f"{name}.py"
    if not path.is_file():
        raise FileNotFoundError(path)
    tools_dir = str(path.parent)
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    spec = importlib.util.spec_from_file_location(f"wt_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    _MODULES[name] = module
    return module


def _run_spec(catalog, name: str, args: dict) -> dict:
    spec = catalog.get(name)
    if spec is None:
        return {"error": f"无线工具不可用: {name}（请检查 WIRELESS_TOOLS_DIR 部署）"}
    return run_tool(spec, args, settings.wireless_tool_timeout)


def _simulate_inproc(mod: str, bits: list[int], snr_db: float, seed: int) -> dict:
    """进程内链路仿真（快且无参数长度限制）。"""
    import numpy as np

    nm = _tool_module("nr_modulation")
    aw = _tool_module("awgn")
    be = _tool_module("biterr")

    bits_arr = np.asarray(bits, dtype=int)
    symbols = nm.modulate(bits_arr, mod)
    # add_awgn 对 ndarray 会按 float 解析而丢虚部，必须传 {real, imag}
    signal = {"real": np.real(symbols).tolist(), "imag": np.imag(symbols).tolist()}
    received, variance = aw.add_awgn(signal, snr_db, signal_power="measured", power_type="db", seed=seed)
    demod = np.asarray(nm.demodulate(received, mod))
    if demod.size != bits_arr.size:
        return {"step": "demodulation", "error": f"解调比特数 {demod.size} 与原始 {bits_arr.size} 不一致"}
    num, ratio, _, _ = be.bit_errors(bits_arr, demod)
    return {
        "n_bits": int(bits_arr.size),
        "n_symbols": int(symbols.size),
        "num_errors": int(num),
        "ber": float(ratio),
        "noise_variance": float(variance),
    }


def _simulate(catalog, mod: str, bits: list[int], snr_db: float, seed: int) -> dict:
    """跑一次完整链路：调制 → 加噪 → 解调 → 误码率。返回摘要或 {'step','error'}。"""
    bitstr = ",".join(map(str, bits))

    r1 = _run_spec(catalog, "nr_modulation", {"mod": mod, "bits": bitstr})
    if "symbols_real" not in r1:
        return {"step": "modulation", "error": r1.get("error", r1)}

    signal = json.dumps({"real": r1["symbols_real"], "imag": r1["symbols_imag"]})
    r2 = _run_spec(catalog, "awgn", {"signal": signal, "snr": snr_db, "signal_power": "measured", "seed": seed})
    if "signal_real" not in r2:
        return {"step": "awgn", "error": r2.get("error", r2)}

    # 虚部为负必须用减号，避免 "+-" 被静默截断
    symbols = "[" + ",".join(
        f"{a:.10g}{b:+.10g}j" for a, b in zip(r2["signal_real"], r2["signal_imag"])
    ) + "]"
    r3 = _run_spec(catalog, "nr_modulation", {"mod": mod, "inverse": True, "symbols": symbols})
    demod_bits = r3.get("bits")
    if not isinstance(demod_bits, list):
        return {"step": "demodulation", "error": r3.get("error", r3)}
    if len(demod_bits) != len(bits):
        return {"step": "demodulation", "error": f"解调比特数 {len(demod_bits)} 与原始 {len(bits)} 不一致"}

    r4 = _run_spec(catalog, "biterr", {
        "x": "[" + bitstr + "]",
        "y": "[" + ",".join(map(str, demod_bits)) + "]",
    })
    if "num_errors" not in r4:
        return {"step": "biterr", "error": r4.get("error", r4)}

    return {
        "n_bits": len(bits),
        "n_symbols": len(r1["symbols_real"]),
        "num_errors": r4["num_errors"],
        "ber": r4["error_ratio"],
        "noise_variance": r2.get("noise_variance"),
    }


def _simulate_any(catalog, mod: str, bits: list[int], snr_db: float, seed: int) -> dict:
    """优先进程内仿真；不可用时回退 CLI。"""
    try:
        return _simulate_inproc(mod, bits, snr_db, seed)
    except Exception:  # noqa: BLE001 模块缺失/依赖问题 → 回退 CLI
        return _simulate(catalog, mod, bits, snr_db, seed)


def _parse_bits(provided: Any) -> list[int] | None:
    if not provided:
        return None
    raw = str(provided).replace(" ", "")
    if "," in raw:
        parts = [x for x in raw.split(",") if x.strip() in {"0", "1"}]
        return [int(x) for x in parts]
    return [int(ch) for ch in raw if ch in "01"]


def _make_bits(n_bits: int, seed: int) -> list[int]:
    rng = random.Random(seed)
    return [rng.randint(0, 1) for _ in range(n_bits)]


def _data_dir(sub: str) -> Path:
    path = Path(settings.agent_data_dir) / sub
    path.mkdir(parents=True, exist_ok=True)
    return path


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

    bits = _parse_bits(args.get("bits"))
    if bits is None:
        if n_bits % BITS_PER_SYMBOL[mod]:
            return {"error": f"{mod} 要求 n_bits 为 {BITS_PER_SYMBOL[mod]} 的整数倍"}
        bits = _make_bits(n_bits, seed)
    elif not bits or len(bits) % BITS_PER_SYMBOL[mod]:
        return {"error": "提供的 bits 长度不合法"}

    catalog = load_wireless_catalog()
    if not catalog:
        return {"error": "无线工具目录不可用（部署缺失 packages/wireless_tools 或路径未配置）"}

    result = _simulate_any(catalog, mod, bits, snr_db, seed)
    if "error" in result:
        return result
    return {
        "modulation": mod,
        "snr_db": snr_db,
        "n_bits": result["n_bits"],
        "n_symbols": result["n_symbols"],
        "num_errors": result["num_errors"],
        "ber": result["ber"],
        "noise_variance": result["noise_variance"],
        "note": "0 误码时说明当前 SNR 对该调制过高，可降低 snr_db 观察误码。",
    }


async def _link_ber_curve(args: dict[str, Any], ctx: ToolContext) -> dict:
    """批量 BER 曲线：SNR 扫描，返回点表并把 CSV 落盘。"""
    mod = str(args.get("mod") or "QPSK").upper()
    if mod not in SUPPORTED_MODS:
        return {"error": f"不支持的调制 {mod}，可选：{', '.join(SUPPORTED_MODS)}"}
    try:
        snr_start = float(args.get("snr_start") if args.get("snr_start") is not None else 0)
        snr_end = float(args.get("snr_end") if args.get("snr_end") is not None else 10)
        snr_step = float(args.get("snr_step") if args.get("snr_step") is not None else 2)
        n_bits = int(args.get("n_bits") or 1000)
        seed = int(args.get("seed") or 1)
    except (TypeError, ValueError):
        return {"error": "snr_start/snr_end/snr_step/n_bits/seed 必须是数字"}
    if snr_step <= 0 or snr_end < snr_start:
        return {"error": "需满足 snr_step > 0 且 snr_end >= snr_start"}
    points_count = int((snr_end - snr_start) / snr_step) + 1
    if points_count > 20:
        return {"error": f"扫描点数为 {points_count}，超过上限 20（请增大 snr_step）"}
    if not 1 <= n_bits <= 20_000 or n_bits % BITS_PER_SYMBOL[mod]:
        return {"error": f"n_bits 需在 1..20000 且为 {BITS_PER_SYMBOL[mod]} 的整数倍"}

    catalog = load_wireless_catalog()
    if not catalog:
        return {"error": "无线工具目录不可用（部署缺失 packages/wireless_tools 或路径未配置）"}

    bits = _make_bits(n_bits, seed)
    points: list[dict] = []
    for i in range(points_count):
        snr = round(snr_start + i * snr_step, 3)
        r = _simulate_any(catalog, mod, bits, snr, seed)
        if "error" in r:
            return {"step": r.get("step"), "error": r["error"], "points": points}
        points.append({"snr_db": snr, "num_errors": r["num_errors"], "ber": r["ber"]})

    run_dir = _data_dir(uuid.uuid4().hex[:12])
    csv_path = run_dir / "ber_curve.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["snr_db", "num_errors", "ber"])
        for p in points:
            writer.writerow([p["snr_db"], p["num_errors"], p["ber"]])

    return {
        "modulation": mod,
        "n_bits": n_bits,
        "points": points,
        "csv": str(csv_path),
        "note": "BER=0 的点表示该 SNR 下未观测到误码；增大 n_bits 可获得更细的曲线。",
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
                    "n_bits": {"type": "integer", "description": "比特数，默认 64（需为每符号比特数的整数倍）"},
                    "snr_db": {"type": "number", "description": "AWGN 信噪比 dB，默认 10"},
                    "seed": {"type": "integer", "description": "随机种子，默认 1"},
                    "bits": {"type": "string", "description": "可选，自定义比特串（逗号分隔或 0101 连续串）"},
                },
                "required": [],
            },
            handler=_link_ber_sim,
        )
    )
    reg.register(
        Tool(
            name="link_ber_curve",
            description=(
                "批量 BER 曲线：对一段 SNR 区间逐点跑链路仿真，返回 SNR-BER 点表并落盘 CSV。"
                "适合“画 BER 曲线 / 扫 SNR”类请求。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "mod": {"type": "string", "enum": list(SUPPORTED_MODS), "description": "调制方式，默认 QPSK"},
                    "snr_start": {"type": "number", "description": "起始 SNR dB，默认 0"},
                    "snr_end": {"type": "number", "description": "结束 SNR dB，默认 10"},
                    "snr_step": {"type": "number", "description": "步长 dB，默认 2（点数上限 20）"},
                    "n_bits": {"type": "integer", "description": "每点比特数，默认 1000（上限 20000）"},
                    "seed": {"type": "integer", "description": "随机种子，默认 1"},
                },
                "required": [],
            },
            handler=_link_ber_curve,
        )
    )
