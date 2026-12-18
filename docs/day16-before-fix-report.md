# 电商售后 Agent 回归测试报告

- **运行时间**：2026-12-18 12:56:19 +0800
- **运行模式**：`real-llm`
- **用例文件**：`evals\cases\day16_llm_representative.json`
- **总计**：5 条 | **通过**：1 条 | **失败**：4 条

## 一、汇总表

| 用例 ID | 分类 | 标题 | 检查通过/总数 | 耗时 | 结果 | 失败检查项 |
| :--- | :--- | :--- | :---: | :---: | :---: | :--- |
| `L01_colloquial_vague_start` | ambiguity | 模糊开场触发查单与多轮澄清（那单不太满意 → 第1单 → 白色保温杯 → 1件 → 确认） | 0/5 | 3337.7 ms | **FAIL** | `final_stage`, `ticket_count`, `ticket.exists`, `order_quota.reserved_amount_cents`, `order_quota.available_amount_cents` |
| `L02_colloquial_reason_cracked` | review | 口语化破损原因（外壳摔裂了）触发人工审核 | 0/3 | 2205.8 ms | **FAIL** | `final_stage`, `ticket_count`, `ticket.exists` |
| `L03_colloquial_confirm_phrase` | normal | 确认阶段使用口语化同意（行，麻烦帮我办了吧） | 6/6 | 1778.3 ms | **PASS** | — |
| `L04_colloquial_single_turn_mixed` | review | 单轮同时含订单/商品/数量与口语原因（外壳有裂纹） | 0/3 | 507.7 ms | **FAIL** | `final_stage`, `ticket_count`, `ticket.exists` |
| `L05_colloquial_timeout_recovery` | timeout_retry | 口语化表达叠加提交后超时恢复 | 0/7 | 1751.1 ms | **FAIL** | `final_stage`, `recovery_action`, `ticket_count`, `ticket.exists`, `tool_calls.create_count`, `tool_calls.lookup_count`, `tool_calls.same_request_id` |

## 二、失败明细

### `L01_colloquial_vague_start` — 模糊开场触发查单与多轮澄清（那单不太满意 → 第1单 → 白色保温杯 → 1件 → 确认）

| 失败检查项 | 期望值 | 实际值 | 说明 |
| :--- | :--- | :--- | :--- |
| `final_stage` | `submitted` | `collecting` | 期望 'submitted'，实际 'collecting' |
| `ticket_count` | `1` | `0` | 期望 1，实际 0 |
| `ticket.exists` | `至少存在 1 张新增工单` | `0 张新增工单` | 期望校验新增工单字段，但数据库无新增工单 |
| `order_quota.reserved_amount_cents` | `6000` | `0` | 期望 6000，实际 0 |
| `order_quota.available_amount_cents` | `15500` | `21500` | 期望 15500，实际 21500 |

### `L02_colloquial_reason_cracked` — 口语化破损原因（外壳摔裂了）触发人工审核

| 失败检查项 | 期望值 | 实际值 | 说明 |
| :--- | :--- | :--- | :--- |
| `final_stage` | `submitted` | `clarifying` | 期望 'submitted'，实际 'clarifying' |
| `ticket_count` | `1` | `0` | 期望 1，实际 0 |
| `ticket.exists` | `至少存在 1 张新增工单` | `0 张新增工单` | 期望校验新增工单字段，但数据库无新增工单 |

### `L04_colloquial_single_turn_mixed` — 单轮同时含订单/商品/数量与口语原因（外壳有裂纹）

| 失败检查项 | 期望值 | 实际值 | 说明 |
| :--- | :--- | :--- | :--- |
| `final_stage` | `submitted` | `collecting` | 期望 'submitted'，实际 'collecting' |
| `ticket_count` | `1` | `0` | 期望 1，实际 0 |
| `ticket.exists` | `至少存在 1 张新增工单` | `0 张新增工单` | 期望校验新增工单字段，但数据库无新增工单 |

### `L05_colloquial_timeout_recovery` — 口语化表达叠加提交后超时恢复

| 失败检查项 | 期望值 | 实际值 | 说明 |
| :--- | :--- | :--- | :--- |
| `final_stage` | `submitted` | `confirming` | 期望 'submitted'，实际 'confirming' |
| `recovery_action` | `RECOVERED_BY_LOOKUP` | `None` | 期望 'RECOVERED_BY_LOOKUP'，实际 None |
| `ticket_count` | `1` | `0` | 期望 1，实际 0 |
| `ticket.exists` | `至少存在 1 张新增工单` | `0 张新增工单` | 期望校验新增工单字段，但数据库无新增工单 |
| `tool_calls.create_count` | `1` | `0` | 期望 1，实际 0 |
| `tool_calls.lookup_count` | `1` | `0` | 期望 1，实际 0 |
| `tool_calls.same_request_id` | `1` | `0` | 期望 1，实际 0 |

