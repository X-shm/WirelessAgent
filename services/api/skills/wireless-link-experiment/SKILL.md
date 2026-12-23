---
name: wireless-link-experiment
description: |
  无线链路评估与优化实验：算容量 → 诊断链路 → 优化 MCS/TBS → 闭环校验。
  当用户要做「链路评估 / 链路优化 / 容量评估 / 链路诊断实验」时触发；参数由使用者填写后执行。
user-invocable: true
---

# 无线链路评估与优化实验

## 第一步：请用户填写参数（必须）

用户要做链路评估/优化实验但**没给参数**时，**先向用户询问参数，不要自行套用默认值直接跑**：
- **SNR（dB）**
- **带宽（Hz 或 MHz）**
- **PRB 数**
- 层数、MCS 表（默认建议 PDSCH）、链路余量（dB）——可选，用户未指定时可说明将使用常规取值

等用户给出参数后再执行。

## 流程（用户已提供参数后，依次调用工具，共 5 步）

1. **算容量（基准）**
   调 `link_capacity`，args `{"snr_db":<SNR>,"bandwidth_hz":<带宽>}`。
   记下 `spectral_efficiency_bps_hz`、`capacity_bps`。

2. **诊断链路**
   调 `radio_link_diagnosis`，args `{"snr_db":<SNR>}`。
   记下 `status`、`findings`、`recommended_next_tool`。

3. **基线 MCS/TBS**（用于第 5 步对比）
   调 `link_adaptation_optimizer`，args `{"snr_db":<SNR>,"nprb":<PRB>,"max_mcs":5}`。
   记下 `estimated_peak_mbps` 作为 baseline。

4. **优化 MCS/TBS**
   调 `link_adaptation_optimizer`，args `{"snr_db":<SNR>,"nprb":<PRB>,"table":"PDSCH","layers":<层数>,"margin_db":<余量>}`。
   记下 `recommended_mcs`、`modulation`、`tbs_bits_per_subframe`、`estimated_peak_mbps`。

5. **闭环校验**
   调 `closed_loop_validator`，args
   `{"before":{"throughput_mbps":<第3步 estimated_peak_mbps>},"after":{"throughput_mbps":<第4步 estimated_peak_mbps>}}`。
   记下 `accepted`、`score`、`rollback_recommended`。

## 输出
- 报告：容量、诊断结论、推荐 MCS/调制/TBS、优化前后吞吐、闭环是否达标（使用用户填写的参数）。
- 所有数值必须来自工具返回，不要用 LLM 心算替代。
- 中文作答，公式用 Unicode，dB 保留一位小数。
