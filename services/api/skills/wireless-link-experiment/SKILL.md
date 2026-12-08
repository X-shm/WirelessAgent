---
name: wireless-link-experiment
description: |
  无线链路评估与优化实验：算容量 → 诊断链路 → 优化 MCS/TBS → 闭环校验。
  当用户要做「链路评估 / 链路优化 / 容量评估 / 链路诊断实验」但未给参数时触发，用默认参数直接跑。
user-invocable: true
---

# 无线链路评估与优化实验

用户要做链路评估/优化实验但没给参数时，**直接用下面默认参数跑完整闭环**，跑完告知可改参数重跑。
不要因为缺参数就反问用户。

## 默认参数
- SNR：15 dB；带宽：10 MHz（10000000 Hz）；PRB：25；层数：1；MCS 表：PDSCH；链路余量：2 dB

## 流程（依次调用工具，共 5 步）

1. **算容量（基准）**
   调 `link_capacity`，args `{"snr_db":15,"bandwidth_hz":10000000}`。
   记下 `spectral_efficiency_bps_hz`、`capacity_bps`。

2. **诊断链路**
   调 `radio_link_diagnosis`，args `{"snr_db":15}`。
   记下 `status`、`findings`、`recommended_next_tool`。

3. **基线 MCS/TBS**（用于第 5 步对比）
   调 `link_adaptation_optimizer`，args `{"snr_db":15,"nprb":25,"max_mcs":5}`。
   记下 `estimated_peak_mbps` 作为 baseline。

4. **优化 MCS/TBS**
   调 `link_adaptation_optimizer`，args `{"snr_db":15,"nprb":25,"table":"PDSCH","layers":1,"margin_db":2}`。
   记下 `recommended_mcs`、`modulation`、`tbs_bits_per_subframe`、`estimated_peak_mbps`。

5. **闭环校验**
   调 `closed_loop_validator`，args
   `{"before":{"throughput_mbps":<第3步 estimated_peak_mbps>},"after":{"throughput_mbps":<第4步 estimated_peak_mbps>}}`。
   记下 `accepted`、`score`、`rollback_recommended`。

## 输出
- 报告：容量、诊断结论、推荐 MCS/调制/TBS、优化前后吞吐、闭环是否达标。
- 最后加一句：「以上为默认参数（SNR=15dB / 带宽=10MHz / 25 PRB）的结果，可指定 SNR、带宽、PRB 重跑。」

## 注意
- 所有数值必须来自工具返回，不要用 LLM 心算替代。
- 中文作答，公式用 Unicode，dB 保留一位小数。
