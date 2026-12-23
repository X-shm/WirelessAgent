---
name: nr-link-simulation
description: |
  5G 链路级 BER 仿真实验：调制 → AWGN 加噪 → 解调 → 算误码率。
  当用户要做「链路仿真 / BER 仿真 / 误码率仿真」时触发；参数由使用者填写后执行。
user-invocable: true
---

# 5G 链路仿真实验（调制 → 加噪 → 解调 → BER）

## 第一步：请用户填写参数（必须）

用户要做链路仿真但**没有给出参数**时，**先向用户提问，不要自行套用默认值直接跑**。

需要用户提供的参数：
- **调制方式**：BPSK / QPSK / 16QAM / 64QAM / 256QAM
- **SNR（dB）**：信道信噪比
- **比特数**：总比特数（需为每符号比特数的整数倍，如 QPSK 为偶数、16QAM 为 4 的倍数）

可选参数：
- 随机种子 `seed`（默认 1）；或自定义比特串 `bits`
- 若用户要「画 BER 曲线 / 扫 SNR」：改为询问 SNR 起始值、结束值、步长和每点比特数

用简短清单请用户回复；**等用户给出参数后**再进入下一步。

## 第二步：执行（用户已提供参数后）

调 `link_ber_sim`，args：
`{"mod":<调制>,"snr_db":<SNR>,"n_bits":<比特数>,"seed":1}`

若用户给了具体比特串（如 1,1,0,1）→ 传 `bits`，并让 `n_bits` 与其长度一致。

工具会在后端一次跑完 4 步（调制 → 加噪 → 解调 → 误码率），返回：
`modulation`、`snr_db`、`n_bits`、`n_symbols`、`num_errors`、`ber`、`noise_variance`。

> 不要自己分步调用 `nr_modulation` / `awgn` / `biterr` 并手工在步骤间搬运数组——
> 大规模数据会被存为不透明引用而无法继续传递。`link_ber_sim` 专为此设计。

## BER 曲线
- 用户要「画 BER 曲线 / 扫 SNR」→ 调 `link_ber_curve`（snr_start/snr_end/snr_step/n_bits），
  用返回的 `points` 在回答里整理成表格（SNR | 误码数 | BER），并说明 CSV 已落盘。

## 输出
- 报告：调制方式、SNR、比特数、误码数、误码率（即用户填写的参数）。
- 若误码为 0：说明「当前 SNR 对该调制偏宽松（如 QPSK@10dB 理论 BER≈4×10⁻⁶），可降低 snr_db（如 0 或 -3）观察误码」。

## 注意
- 所有数值必须来自工具返回，不要心算替代。
- 中文作答，公式用 Unicode，dB 保留一位小数。
