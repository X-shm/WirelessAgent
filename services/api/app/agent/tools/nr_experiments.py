"""5G 仿真实验复合工具：编码增益 / EVM-SNR 曲线 / 吞吐-SNR 曲线。

全部进程内调用无线工具模块，大数组不经过模型上下文，只返回摘要与曲线点表。
"""
from __future__ import annotations

import csv
import math
import uuid
from typing import Any

from app.agent.tools.link_sim import (
    BITS_PER_SYMBOL,
    SUPPORTED_MODS,
    _data_dir,
    _make_bits,
    _simulate_any,
    _tool_module,
)
from app.agent.tools.registry import Tool, ToolContext, ToolRegistry
from app.services.wireless_tool_runner import load_wireless_catalog

MAX_POINTS = 20


def _float_arg(args: dict, key: str, default: float) -> float:
    value = args.get(key)
    return float(default if value is None else value)


def _int_arg(args: dict, key: str, default: int) -> int:
    value = args.get(key)
    return int(default if value is None else value)


def _write_csv(prefix: str, header: list[str], rows: list[list]) -> str:
    run_dir = _data_dir(uuid.uuid4().hex[:12])
    path = run_dir / f"{prefix}.csv"
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)
    return str(path)


# ---------------------------------------------------------------- LDPC 编码增益

async def _nr_ldpc_ber_sim(args: dict[str, Any], ctx: ToolContext) -> dict:
    import numpy as np

    mod = str(args.get("mod") or "QPSK").upper()
    if mod not in SUPPORTED_MODS:
        return {"error": f"不支持的调制 {mod}，可选：{', '.join(SUPPORTED_MODS)}"}
    snr_db = _float_arg(args, "snr_db", 0.0)
    bgn = _int_arg(args, "bgn", 1)
    zc = _int_arg(args, "zc", 64)
    max_iter = _int_arg(args, "max_iter", 20)
    seed = _int_arg(args, "seed", 1)
    if bgn not in (1, 2):
        return {"error": "bgn 只能是 1 或 2"}
    if not 2 <= zc <= 384:
        return {"error": "zc（提升因子）需在 2..384"}
    if max_iter < 1:
        return {"error": "max_iter 需 >= 1"}

    try:
        nm = _tool_module("nr_modulation")
        aw = _tool_module("awgn")
        ld = _tool_module("nr_ldpc")
        be = _tool_module("biterr")
    except Exception as e:  # noqa: BLE001
        return {"error": f"无线工具模块不可用: {e}"}

    nsys = 22 if bgn == 1 else 10
    info = np.asarray(_make_bits(nsys * zc, seed), dtype=np.int8)
    try:
        codeword = np.asarray(ld.encode(info, bgn, zc))
        symbols = nm.modulate(codeword, mod)
        received, variance = aw.add_awgn(
            {"real": np.real(symbols).tolist(), "imag": np.imag(symbols).tolist()},
            snr_db, signal_power="measured", power_type="db", seed=seed,
        )
        llr = nm.soft_demodulate(received, mod, variance)
        decoded = np.asarray(ld.decode(llr, bgn, max_iter), dtype=np.int64)[: info.size]
        coded_ber = float(be.bit_errors(np.asarray(info, dtype=np.int64), decoded)[1])
    except Exception as e:  # noqa: BLE001
        return {"error": f"LDPC 链路执行失败: {e}"}

    # 无编码对照：相同数量信息比特直接调制
    uncoded = _simulate_any(load_wireless_catalog(), mod, info.tolist(), snr_db, seed)
    if "error" in uncoded:
        return {"step": "uncoded", "error": uncoded["error"]}

    return {
        "modulation": mod,
        "snr_db": snr_db,
        "bgn": bgn,
        "zc": zc,
        "max_iter": max_iter,
        "info_bits": int(info.size),
        "codeword_bits": int(codeword.size),
        "coded_ber": coded_ber,
        "uncoded_ber": uncoded["ber"],
        "note": "编码链路的码率低于 1：低 SNR 下短块解码可能不如无编码，越过门限后 coded_ber 会显著低于 uncoded_ber（编码增益）。",
    }


# ---------------------------------------------------------------- EVM 曲线

async def _nr_evm_curve(args: dict[str, Any], ctx: ToolContext) -> dict:
    import numpy as np

    mod = str(args.get("mod") or "QPSK").upper()
    if mod not in SUPPORTED_MODS:
        return {"error": f"不支持的调制 {mod}，可选：{', '.join(SUPPORTED_MODS)}"}
    try:
        snr_start = _float_arg(args, "snr_start", -5)
        snr_end = _float_arg(args, "snr_end", 20)
        snr_step = _float_arg(args, "snr_step", 5)
        n_bits = _int_arg(args, "n_bits", 2000)
        seed = _int_arg(args, "seed", 1)
    except (TypeError, ValueError):
        return {"error": "snr/n_bits/seed 必须是数字"}
    if snr_step <= 0 or snr_end < snr_start:
        return {"error": "需满足 snr_step > 0 且 snr_end >= snr_start"}
    points_count = int((snr_end - snr_start) / snr_step) + 1
    if points_count > MAX_POINTS:
        return {"error": f"扫描点数为 {points_count}，超过上限 {MAX_POINTS}（请增大 snr_step）"}
    if not 1 <= n_bits <= 200_000 or n_bits % BITS_PER_SYMBOL[mod]:
        return {"error": f"n_bits 需在 1..200000 且为 {BITS_PER_SYMBOL[mod]} 的整数倍"}

    try:
        nm = _tool_module("nr_modulation")
        aw = _tool_module("awgn")
        evm_mod = _tool_module("nr_evm")
    except Exception as e:  # noqa: BLE001
        return {"error": f"无线工具模块不可用: {e}"}

    bits = np.asarray(_make_bits(n_bits, seed), dtype=int)
    reference = nm.modulate(bits, mod)

    points: list[dict] = []
    for i in range(points_count):
        snr = round(snr_start + i * snr_step, 3)
        received, _ = aw.add_awgn(
            {"real": np.real(reference).tolist(), "imag": np.imag(reference).tolist()},
            snr, signal_power="measured", power_type="db", seed=seed,
        )
        try:
            rms, peak, _ = evm_mod.measure_evm(received, reference)
        except Exception as e:  # noqa: BLE001
            return {"step": "evm", "error": str(e), "points": points}
        points.append({
            "snr_db": snr,
            "evm_rms_percent": round(rms * 100, 3),
            "evm_peak_percent": round(peak * 100, 3),
        })

    csv_path = _write_csv(
        "evm_curve", ["snr_db", "evm_rms_percent", "evm_peak_percent"],
        [[p["snr_db"], p["evm_rms_percent"], p["evm_peak_percent"]] for p in points],
    )
    return {
        "modulation": mod,
        "n_bits": n_bits,
        "points": points,
        "csv": csv_path,
        "note": "EVM 随 SNR 升高而下降；EVM RMS 低于约 12.5% 时 64QAM 仍可解调。",
    }


# ---------------------------------------------------------------- 吞吐曲线

# 各调制在未编码、码率≈0.5 时 BER≈10% 所需的 SNR（本仓库仿真引擎标定）
_MOD_THRESHOLD_DB = {
    "QPSK": 3.0,
    "PI/2-BPSK": 3.0,
    "16QAM": 8.0,
    "64QAM": 13.0,
    "256QAM": 18.0,
    "1024QAM": 23.0,
}


def _mcs_for_snr(snr_db: float, table_name: str, margin_db: float = 0.0) -> dict:
    """按实测调制门限 + 码率修正选最高可用 MCS（未编码 BER≈10% 准则）。"""
    mcs_mod = _tool_module("nr_mcs_tables")
    table = mcs_mod.get_mcs_table(table_name)
    chosen = table[0][0]
    best_se = -1.0
    for row in table:
        index, modulation, tcr, se = row[0], str(row[1]), row[3], row[4]
        base = _MOD_THRESHOLD_DB.get(modulation.upper().replace("/", ""))
        if base is None or se is None or tcr is None:
            continue
        tcr = float(tcr)
        # 码率高于 0.5 需要更多 SNR
        required = base + 10 * math.log10(max(tcr, 1e-3) / 0.5) + margin_db
        if snr_db >= required and se > best_se:
            chosen, best_se = index, se
    return mcs_mod.get_mcs_info(chosen, table_name)


async def _nr_throughput_curve(args: dict[str, Any], ctx: ToolContext) -> dict:
    try:
        snr_start = _float_arg(args, "snr_start", 0)
        snr_end = _float_arg(args, "snr_end", 20)
        snr_step = _float_arg(args, "snr_step", 5)
        nprb = _int_arg(args, "nprb", 25)
        nlayers = _int_arg(args, "nlayers", 1)
        n_bits = _int_arg(args, "n_bits", 4000)
        seed = _int_arg(args, "seed", 1)
        margin_db = _float_arg(args, "margin_db", 0)
        nre_per_prb = _int_arg(args, "nre_per_prb", 144)
    except (TypeError, ValueError):
        return {"error": "参数必须是数字"}
    table_name = str(args.get("table") or "QAM64Table")
    if snr_step <= 0 or snr_end < snr_start:
        return {"error": "需满足 snr_step > 0 且 snr_end >= snr_start"}
    points_count = int((snr_end - snr_start) / snr_step) + 1
    if points_count > MAX_POINTS:
        return {"error": f"扫描点数为 {points_count}，超过上限 {MAX_POINTS}（请增大 snr_step）"}
    if not 1 <= nprb <= 275 or not 1 <= nlayers <= 8:
        return {"error": "nprb 需在 1..275，nlayers 需在 1..8"}
    if not 1 <= nre_per_prb <= 156:
        return {"error": "nre_per_prb 需在 1..156（每 PRB 的 RE 数）"}
    if not 1 <= n_bits <= 200_000:
        return {"error": "n_bits 需在 1..200000"}

    try:
        tbs_mod = _tool_module("nr_tbs")
    except Exception as e:  # noqa: BLE001
        return {"error": f"无线工具模块不可用: {e}"}

    catalog = load_wireless_catalog()
    if not catalog:
        return {"error": "无线工具目录不可用（部署缺失 packages/wireless_tools 或路径未配置）"}

    points: list[dict] = []
    for i in range(points_count):
        snr = round(snr_start + i * snr_step, 3)
        try:
            mcs = _mcs_for_snr(snr, table_name, margin_db)
        except Exception as e:  # noqa: BLE001
            return {"step": "mcs", "error": str(e), "points": points}
        modulation = str(mcs["modulation"]).upper()
        if modulation not in BITS_PER_SYMBOL:
            return {"step": "mcs", "error": f"MCS 表返回异常调制 {modulation}", "points": points}
        n_bits_adj = n_bits - (n_bits % BITS_PER_SYMBOL[modulation])
        try:
            tb_size = tbs_mod.tbs(modulation, nlayers, nprb, nre_per_prb, float(mcs["target_code_rate"]))
        except Exception as e:  # noqa: BLE001
            return {"step": "tbs", "error": str(e), "points": points}
        sim = _simulate_any(catalog, modulation, _make_bits(n_bits_adj, seed), snr, seed)
        if "error" in sim:
            return {"step": sim.get("step"), "error": sim["error"], "points": points}
        # 每时隙（1ms，SCS 15kHz）一个 TB，1s = 1000 个时隙
        throughput_mbps = tb_size * 1000 * (1 - sim["ber"]) / 1e6
        points.append({
            "snr_db": snr,
            "mcs": mcs["mcs_index"],
            "modulation": modulation,
            "tbs_bits": int(tb_size),
            "ber": sim["ber"],
            "throughput_mbps": round(throughput_mbps, 3),
        })

    csv_path = _write_csv(
        "throughput_curve",
        ["snr_db", "mcs", "modulation", "tbs_bits", "ber", "throughput_mbps"],
        [[p["snr_db"], p["mcs"], p["modulation"], p["tbs_bits"], p["ber"], p["throughput_mbps"]] for p in points],
    )
    return {
        "nprb": nprb,
        "nlayers": nlayers,
        "table": table_name,
        "points": points,
        "csv": csv_path,
        "note": "吞吐 = TBS × 1000 时隙/s × (1−BER)；MCS 按香农界 + 余量自适应选择。",
    }


def register_nr_experiments(reg: ToolRegistry) -> None:
    reg.register(
        Tool(
            name="nr_ldpc_ber_sim",
            description=(
                "5G LDPC 编码增益实验：随机信息比特 → LDPC 编码 → 调制 → AWGN → 软解调 → LDPC 解码，"
                "对比有/无编码的 BER。适合“编码增益/纠错性能”类仿真。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "mod": {"type": "string", "enum": list(SUPPORTED_MODS), "description": "调制，默认 QPSK"},
                    "snr_db": {"type": "number", "description": "SNR dB，默认 0"},
                    "bgn": {"type": "integer", "description": "基图 1 或 2，默认 1"},
                    "zc": {"type": "integer", "description": "提升因子 2..384，默认 64（越大越接近门限性能）"},
                    "max_iter": {"type": "integer", "description": "解码迭代次数，默认 20"},
                    "seed": {"type": "integer", "description": "随机种子，默认 1"},
                },
                "required": [],
            },
            handler=_nr_ldpc_ber_sim,
        )
    )
    reg.register(
        Tool(
            name="nr_evm_curve",
            description="EVM-SNR 曲线实验：调制 → 加噪 → 测量 EVM，返回各 SNR 的 EVM RMS/峰值并落盘 CSV。",
            parameters={
                "type": "object",
                "properties": {
                    "mod": {"type": "string", "enum": list(SUPPORTED_MODS), "description": "调制，默认 QPSK"},
                    "snr_start": {"type": "number", "description": "起始 SNR dB，默认 -5"},
                    "snr_end": {"type": "number", "description": "结束 SNR dB，默认 20"},
                    "snr_step": {"type": "number", "description": "步长 dB，默认 5（点数上限 20）"},
                    "n_bits": {"type": "integer", "description": "每点比特数，默认 2000"},
                    "seed": {"type": "integer", "description": "随机种子，默认 1"},
                },
                "required": [],
            },
            handler=_nr_evm_curve,
        )
    )
    reg.register(
        Tool(
            name="nr_throughput_curve",
            description=(
                "吞吐-SNR 曲线实验：按 SNR 自适应选 MCS（香农界+余量）→ 算 TBS → 跑链路 BER → 得吞吐，"
                "返回点表并落盘 CSV。适合“链路吞吐仿真”类报告。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "snr_start": {"type": "number", "description": "起始 SNR dB，默认 0"},
                    "snr_end": {"type": "number", "description": "结束 SNR dB，默认 20"},
                    "snr_step": {"type": "number", "description": "步长 dB，默认 5（点数上限 20）"},
                    "nprb": {"type": "integer", "description": "PRB 数，默认 25"},
                    "nlayers": {"type": "integer", "description": "层数，默认 1"},
                    "n_bits": {"type": "integer", "description": "每点仿真比特数，默认 4000"},
                    "nre_per_prb": {"type": "integer", "description": "每 PRB 的 RE 数，默认 144"},
                    "margin_db": {"type": "number", "description": "MCS 选择余量 dB，默认 0"},
                    "table": {"type": "string", "description": "MCS 表，默认 QAM64Table"},
                    "seed": {"type": "integer", "description": "随机种子，默认 1"},
                },
                "required": [],
            },
            handler=_nr_throughput_curve,
        )
    )
