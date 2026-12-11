---
name: nr-link-simulation
description: |
  5G 链路级 BER 仿真实验：调制 → AWGN 加噪 → 解调 → 算误码率。
  当用户要做「链路仿真 / BER 仿真 / 误码率仿真」但未给参数时触发，用默认参数直接跑。
user-invocable: true
---

# 5G 链路仿真实验（调制 → 加噪 → 解调 → BER）

用户要做链路仿真但没给参数时，**直接用默认参数调用 `link_ber_sim` 一次跑完**，不要反问用户。

## 默认参数
- 调制：QPSK；信道：AWGN；SNR：10 dB；比特数：64

## 做法（只需一次工具调用）
调 `link_ber_sim`，args `{"mod":"QPSK","snr_db":10,"n_bits":64,"seed":1}`。

工具会在后端一次跑完 4 步（调制 → 加噪 → 解调 → 误码率），返回：
`modulation`、`snr_db`、`n_bits`、`n_symbols`、`num_errors`、`ber`、`noise_variance`。

> 不要自己分步调用 `nr_modulation` / `awgn` / `biterr` 并手工在步骤间搬运数组——
> 大规模数据会被存为不透明引用而无法继续传递。`link_ber_sim` 专为此设计。

## 用户给参数时
- 用户说「1000 比特」→ `n_bits: 1000`；说「SNR=0dB」→ `snr_db: 0`；说「16QAM」→ `mod: "16QAM"`。
- 用户给了具体比特串（如 1,1,0,1）→ 传 `bits`，并让 `n_bits` 与其长度一致。
- 用户要「画 BER 曲线 / 扫 SNR」→ 调 `link_ber_curve`（snr_start/snr_end/snr_step/n_bits），
  用返回的 `points` 在回答里整理成表格（SNR | 误码数 | BER），并说明 CSV 已落盘。

## 输出
- 报告：调制方式、SNR、比特数、误码数、误码率。
- 若误码为 0：说明「当前 SNR 对该调制偏宽松（如 QPSK@10dB 理论 BER≈4×10⁻⁶），可降低 snr_db（如 0 或 -3）观察误码」。
- 结尾加一句：「以上为默认参数（QPSK / AWGN / SNR=10dB / 64 比特）的演示结果，可指定调制、SNR、比特数重跑。」

## 注意
- 所有数值必须来自工具返回，不要心算替代。
- 中文作答，公式用 Unicode，dB 保留一位小数。
