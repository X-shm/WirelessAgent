---
name: nr-tbs-mcs
description: |
  5G NR 传输块大小（TBS）与 MCS 查表实验：按调制、层数、PRB、码率算 TBS；按 MCS 索引查调制/码率/谱效。
  当用户问「TBS 多少 / MCS 对应什么调制 / 某个 MCS 的传输块大小」时触发。
user-invocable: true
---

# 5G TBS / MCS 查表实验

用户没给参数时用默认值直接算，不要反问。

## 默认参数
- 调制：QPSK；层数：1；PRB：25；每 PRB 的 RE 数：144；目标码率：0.5

## 流程

1. **算 TBS**：调 `nr_tbs`，args
   `{"modulation":"QPSK","nlayers":1,"nprb":25,"nre-per-prb":144,"tcr":0.5}`
   记下返回的传输块大小。

2. **查 MCS（可选）**：若用户给了 MCS 索引，调 `nr_mcs_tables`，args
   `{"table":"QAM64Table","mcs":<索引>}`，得到调制、目标码率、谱效。

3. **交叉验证（可选）**：用第 2 步的调制与码率再调一次 `nr_tbs`，确认与 MCS 对应的 TBS 一致。

## 用户给参数时
- 「16QAM / 2 层 / 50 PRB」→ 对应填入 `modulation` / `nlayers` / `nprb`。
- 「码率 0.6」→ `tcr: 0.6`；「256QAM」→ `modulation: "256QAM"`。

## 输出
- 报告：调制、层数、PRB、码率 → TBS（比特）；如查了 MCS，附调制/码率/谱效。
- 结尾说明：「以上为默认参数（QPSK/1 层/25 PRB/码率 0.5）的结果，可指定参数重算。」
- 数值必须来自工具返回，不要心算替代。
