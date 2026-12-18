# 电商售后 Agent 回归测试报告

- **运行时间**：2026-12-18 12:44:54 +0800
- **运行模式**：`deterministic-rule (disable_llm_extraction=True)`
- **用例文件**：`evals\cases\day14_core.json`
- **总计**：7 条 | **通过**：7 条 | **失败**：0 条

## 一、汇总表

| 用例 ID | 分类 | 标题 | 检查通过/总数 | 耗时 | 结果 | 失败检查项 |
| :--- | :--- | :--- | :---: | :---: | :---: | :--- |
| `C01_normal_auto_approve` | normal | 正常部分退款申请（单价 ¥15，自动审核通过） | 14/14 | 73.0 ms | **PASS** | — |
| `C02_ambiguity_disambiguate` | ambiguity | 商品歧义多轮澄清（白色 vs 黑色保温杯） | 12/12 | 67.9 ms | **PASS** | — |
| `C03_ambiguity_unconfirmed_no_ticket` | ambiguity | 商品未消歧时直接说确认/随便，绝不建单 | 5/5 | 61.8 ms | **PASS** | — |
| `C04_no_refundable_quota` | quota | 商品已全额退款无可退额度，拦截并展示历史记录 | 9/9 | 45.5 ms | **PASS** | — |
| `C05_manual_review_high_amount` | review | 高金额商品（¥180 > ¥100）触发人工审核 | 13/13 | 68.0 ms | **PASS** | — |
| `C06_timeout_after_commit_recover` | timeout_recovery | 事务提交后超时 → 按原 request_id 反查命中恢复 | 14/14 | 78.7 ms | **PASS** | — |
| `C07_user_cancel_no_ticket` | cancel | 进入确认门禁后用户取消，数据库零新增零预占 | 5/5 | 67.9 ms | **PASS** | — |

## 二、失败明细

本次运行无失败用例，所有断言检查均通过。
