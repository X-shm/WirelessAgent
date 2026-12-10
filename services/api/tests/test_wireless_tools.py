"""无线工具接入单测：目录加载 / CLI 执行 / 检索 / 大数组引用 / BER 曲线。"""
import asyncio

from app.services.wireless_tool_runner import load_wireless_catalog, run_tool
from app.agent.tools.wireless import wireless_directory_prompt, _search_tool, _use_tool


def test_load_wireless_catalog():
    catalog = load_wireless_catalog()
    assert len(catalog) >= 200  # 全量 211 个工具
    for name in ("nr_modulation", "link_capacity", "radio_link_diagnosis", "lte_tbs", "wlan_bcc", "ble_waveform"):
        assert name in catalog, name
    spec = catalog["nr_modulation"]
    assert spec.input_schema["type"] == "object"
    assert "mod" in spec.input_schema["properties"]
    assert spec.product and spec.status


def test_search_tool():
    async def _run():
        res = await _search_tool({"query": "ldpc"}, None)
        assert res["total"] > 0
        assert any("ldpc" in t["name"] for t in res["tools"])
        ble = await _search_tool({"query": "ble", "limit": 5}, None)
        assert all("ble" in (t["name"] + t["description"]).lower() or t["product"] == "Bluetooth Toolbox"
                   for t in ble["tools"])
        miss = await _search_tool({"query": "zzz_not_exist"}, None)
        assert miss["total"] == 0

    asyncio.run(_run())


def test_file_path_restriction(tmp_path):
    catalog = load_wireless_catalog()
    spec = next((s for s in catalog.values() if any(k.endswith("_file") for k in s.inputs)), None)
    assert spec is not None
    file_key = next(k for k in spec.inputs if k.endswith("_file"))
    outside = run_tool(spec, {file_key: "/etc/passwd"}, timeout=10, data_root=tmp_path)
    assert "数据目录内" in outside.get("error", "")
    inside = run_tool(spec, {file_key: "input.json"}, timeout=10, data_root=tmp_path)
    assert "数据目录内" not in str(inside.get("error", ""))


def test_run_nr_modulation():
    spec = load_wireless_catalog()["nr_modulation"]
    result = run_tool(spec, {"mod": "QPSK", "bits": "1,1,0,1"}, timeout=30)
    assert result.get("modulation") == "QPSK"
    assert "symbols_real" in result
    assert "symbols_imag" in result


def test_run_link_capacity():
    spec = load_wireless_catalog()["link_capacity"]
    result = run_tool(spec, {"snr_db": 10, "bandwidth_hz": 1000000}, timeout=30)
    assert "capacity_bps" in result
    assert result["capacity_bps"] > 0


def test_run_radio_link_diagnosis():
    spec = load_wireless_catalog()["radio_link_diagnosis"]
    result = run_tool(
        spec,
        {"snr_db": 0, "frequency_offset_hz": 3000, "cp_samples": 9, "timing_offset_samples": 12},
        timeout=30,
    )
    assert "findings" in result


def test_wireless_directory_prompt():
    directory = wireless_directory_prompt()
    assert "nr_modulation" in directory
    assert "nr_tbs" in directory
    assert "link_capacity" in directory


def test_use_tool_hit_and_miss():
    async def _run():
        hit = await _use_tool({"name": "nr_modulation"}, None)
        assert hit["name"] == "nr_modulation"
        assert "input_schema" in hit
        miss = await _use_tool({"name": "nope"}, None)
        assert "未知无线工具" in miss["error"]

    asyncio.run(_run())


def test_run_awgn():
    spec = load_wireless_catalog()["awgn"]
    result = run_tool(spec, {"signal": "[1,1,1,1]", "snr": 10, "signal_power": "measured", "seed": 1}, timeout=30)
    assert "signal_real" in result
    assert "noise_variance" in result


def test_run_biterr():
    spec = load_wireless_catalog()["biterr"]
    result = run_tool(spec, {"x": "[1,2,3]", "y": "[1,3,0]", "k": 2}, timeout=30)
    assert result["num_errors"] == 3
    assert "error_ratio" in result


def test_run_stdin_tool():
    spec = load_wireless_catalog()["nr_waveform_io"]
    params = '{"grid":{"real":[[0],[0],[0],[0],[0],[0],[0],[0],[0],[0],[0],[0]]},"nfft":128}'
    result = run_tool(spec, {"function": "nrWaveformGenerator", "params": params}, timeout=30)
    assert result["function"] == "nrWaveformGenerator"
    assert "result" in result


def test_resolve_refs():
    from app.agent.orchestrator import _resolve_refs

    store = {"data_0": {"bits": [1, 0, 1], "symbols_real": [0.5, 0.6]}}
    resolved = _resolve_refs({"signal": "$ref:data_0", "snr": 10}, store)
    assert resolved["signal"] == '{"bits": [1, 0, 1], "symbols_real": [0.5, 0.6]}'
    assert resolved["snr"] == 10
    # 点号路径：取字段后序列化，可作下一个工具的大数组入参
    field = _resolve_refs({"real": "$ref:data_0.symbols_real"}, store)
    assert field["real"] == "[0.5, 0.6]"
    # 未知引用/未知字段保持原样
    assert _resolve_refs({"x": "$ref:nope"}, store) == {"x": "$ref:nope"}
    assert _resolve_refs({"x": "$ref:data_0.nope"}, store) == {"x": "$ref:data_0.nope"}


def test_link_ber_curve():
    from app.agent.tools.link_sim import _link_ber_curve

    async def _run():
        return await _link_ber_curve({"mod": "QPSK", "snr_start": 0, "snr_end": 4, "snr_step": 2,
                                      "n_bits": 1000, "seed": 1}, None)

    res = asyncio.run(_run())
    assert res["modulation"] == "QPSK"
    assert len(res["points"]) == 3
    assert all({"snr_db", "num_errors", "ber"} <= set(p) for p in res["points"])
    from pathlib import Path
    assert Path(res["csv"]).is_file()


def test_nr_ldpc_ber_sim_shows_coding_gain():
    from app.agent.tools.nr_experiments import _nr_ldpc_ber_sim

    res = asyncio.run(_nr_ldpc_ber_sim({"snr_db": 2, "zc": 64, "seed": 1}, None))
    assert res["info_bits"] == 22 * 64
    assert res["coded_ber"] < res["uncoded_ber"]


def test_nr_evm_curve():
    from app.agent.tools.nr_experiments import _nr_evm_curve

    res = asyncio.run(_nr_evm_curve({"snr_start": 0, "snr_end": 10, "snr_step": 5, "n_bits": 2000}, None))
    assert len(res["points"]) == 3
    values = [p["evm_rms_percent"] for p in res["points"]]
    assert values[0] > values[1] > values[2]  # SNR 升高 EVM 下降
    from pathlib import Path
    assert Path(res["csv"]).is_file()


def test_nr_throughput_curve():
    from app.agent.tools.nr_experiments import _nr_throughput_curve

    res = asyncio.run(_nr_throughput_curve({"snr_start": 0, "snr_end": 12, "snr_step": 6, "n_bits": 4008}, None))
    assert len(res["points"]) == 3
    values = [p["throughput_mbps"] for p in res["points"]]
    assert values[0] < values[-1]
    assert all(p["tbs_bits"] > 0 for p in res["points"])


def test_link_ber_curve_rejects_too_many_points():
    from app.agent.tools.link_sim import _link_ber_curve

    res = asyncio.run(_link_ber_curve({"snr_start": 0, "snr_end": 10, "snr_step": 0.1}, None))
    assert "超过上限" in res["error"]


def test_link_ber_sim_default():
    from app.agent.tools.link_sim import _link_ber_sim

    result = asyncio.run(_link_ber_sim({}, None))
    assert result["modulation"] == "QPSK"
    assert result["n_bits"] == 64
    assert "ber" in result
    assert "num_errors" in result


def test_link_ber_sim_1000_bits():
    """大规模比特必须走复合工具（数组不经过 LLM 上下文）。"""
    from app.agent.tools.link_sim import _link_ber_sim

    result = asyncio.run(_link_ber_sim({"n_bits": 1000, "snr_db": 10, "seed": 1}, None))
    assert result["n_bits"] == 1000
    assert result["n_symbols"] == 500
    assert "ber" in result


def test_link_ber_sim_low_snr_shows_errors():
    from app.agent.tools.link_sim import _link_ber_sim

    result = asyncio.run(_link_ber_sim({"n_bits": 1000, "snr_db": -3, "seed": 1}, None))
    assert result["num_errors"] > 0
    assert result["ber"] > 0


def test_link_ber_sim_invalid_mod():
    from app.agent.tools.link_sim import _link_ber_sim

    result = asyncio.run(_link_ber_sim({"mod": "8PSK"}, None))
    assert "error" in result


def test_catalog_missing_dir_graceful(monkeypatch):
    from app.config import settings
    import app.agent.tools.wireless as wmod

    monkeypatch.setattr(settings, "wireless_tools_dir", "C:/nonexistent/path/xyz")
    wmod._pool = None  # 清空缓存，触发重新加载
    assert load_wireless_catalog() == {}
    assert wmod.wireless_directory_prompt() == ""
