"""缺参数检测与参数表单定义单测。"""
from app.agent.param_forms import detect_missing_param_form


def test_detect_form_for_link_simulation_without_params():
    form = detect_missing_param_form("做一个5G链路仿真实验")
    assert form is not None
    assert form["skill"] == "nr-link-simulation"
    names = [f["name"] for f in form["fields"]]
    assert {"mod", "snr_db", "n_bits"} <= set(names)
    assert all(f["label"] for f in form["fields"])


def test_no_form_when_params_present():
    assert detect_missing_param_form("5G链路仿真实验：调制方式：QPSK；SNR（dB）：10；比特数：1000") is None
    assert detect_missing_param_form("用 QPSK，SNR 10dB，1000 比特做链路仿真") is None


def test_detect_form_for_other_skills():
    assert detect_missing_param_form("做一下无线链路评估实验")["skill"] == "wireless-link-experiment"
    assert detect_missing_param_form("算一下 TBS")["skill"] == "nr-tbs-mcs"


def test_detect_none_for_unrelated():
    assert detect_missing_param_form("你好") is None
    assert detect_missing_param_form("解释 OFDM 中循环前缀的作用") is None


def test_form_fields_are_serializable():
    import json

    form = detect_missing_param_form("做一个5G链路仿真实验")
    payload = json.dumps({"param_form": form}, ensure_ascii=False)
    assert "param_form" in payload
    assert "nr-link-simulation" in payload
