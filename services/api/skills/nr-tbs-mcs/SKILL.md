---
name: nr-tbs-mcs
description: |
  5G NR 传输块大小（TBS）与 MCS 查表实验：按调制、层数、PRB、码率算 TBS；按 MCS 索引查调制/码率/谱效。
  当用户问「TBS 多少 / MCS 对应什么调制 / 某个 MCS 的传输块大小」时触发；参数由使用者填写后执行。
user-invocable: true
---

# 5G TBS / MCS 查表实验

## 第一步：请用户填写参数（必须）

用户没给参数时，**先向用户询问以下参数，不要自行套用默认值直接算**：
- **调制方式**：BPSK / QPSK / 16QAM / 64QAM / 256QAM
- **层数**（1..8）
- **PRB 数**
- **每 PRB 的 RE 数**（常见 144）
- **目标码率 tcr**（0~1）

等用户给出参数后再执行。

## 流程（用户已提供参数后）

1. **算 TBS**：调 `nr_tbs`，args
   `{"modulation":<调制>,"nlayers":<层数>,"nprb":<PRB>,"nre-per-prb":<RE>,"tcr":<码率>}`
   记下返回的传输块大小。

2. **查 MCS（可选）**：若用户给了 MCS 索引，调 `nr_mcs_tables`，args
   `{"table":"QAM64Table","mcs":<索引>}`，得到调制、目标码率、谱效。

3. **交叉验证（可选）**：用第 2 步的调制与码率再调一次 `nr_tbs`，确认与 MCS 对应的 TBS 一致。

## 输出
- 报告：调制、层数、PRB、码率 → TBS（比特）；如查了 MCS，附调制/码率/谱效。
- 数值必须来自工具返回，不要心算替代。
