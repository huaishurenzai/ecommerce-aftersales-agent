# 电商售后 Agent 回归测试报告

- **运行时间**：2026-12-18 12:51:44 +0800
- **运行模式**：`deterministic-rule (disable_llm_extraction=True)`
- **用例文件**：`evals\cases\day15_dev.json`, `evals\cases\day15_holdout.json`
- **总计**：21 条 | **通过**：21 条 | **失败**：0 条

## 一、汇总表

| 用例 ID | 分类 | 标题 | 检查通过/总数 | 耗时 | 结果 | 失败检查项 |
| :--- | :--- | :--- | :---: | :---: | :---: | :--- |
| `D01_normal_auto_approve` | normal | 单轮给全信息：杯刷退 1 件，自动审核通过 | 12/12 | 66.5 ms | **PASS** | — |
| `D02_normal_multi_turn_collect` | normal | 多轮逐步补全槽位（商品 → 订单 → 原因 → 确认） | 9/9 | 69.6 ms | **PASS** | — |
| `D03_normal_modify_before_confirm` | normal | 提交确认前修改数量（1 件改为 2 件）再确认 | 11/11 | 58.8 ms | **PASS** | — |
| `D04_ambiguity_color_disambiguate` | ambiguity | 商品歧义按颜色消歧（保温杯 → 白色） | 8/8 | 58.7 ms | **PASS** | — |
| `D05_ambiguity_index_disambiguate` | ambiguity | 商品歧义按序号消歧（保温杯 → 第 2 个黑色） | 10/10 | 55.7 ms | **PASS** | — |
| `D06_ambiguity_unknown_product` | ambiguity | 提及订单中不存在的商品（吹风机），拦截并列出候选 | 7/7 | 39.9 ms | **PASS** | — |
| `D07_ambiguity_force_confirm_blocked` | ambiguity | 商品未消歧时回复随便退一个，绝不建单 | 5/5 | 47.9 ms | **PASS** | — |
| `D08_ambiguity_order_auto_match` | ambiguity | 未提供订单号，按唯一商品名自动定位订单再消歧 | 8/8 | 59.8 ms | **PASS** | — |
| `D09_history_item_zero_quota` | history_quota | 历史已全退商品（运动袜）拦截并展示历史工单 | 9/9 | 41.2 ms | **PASS** | — |
| `D10_history_over_remaining_then_adjust` | history_quota | T恤已退1件，申请2件被拦截后改为1件并成功 | 12/12 | 56.4 ms | **PASS** | — |
| `D11_history_order_zero_quota` | history_quota | 整单已无剩余可退总额，直接前置拦截 | 6/6 | 38.4 ms | **PASS** | — |
| `D12_review_high_amount` | review | 高金额商品（¥180 > ¥100）触发 R1_HIGH_AMOUNT | 10/10 | 46.0 ms | **PASS** | — |
| `D13_review_sensitive_reason` | review | 小额商品但原因破损（DAMAGED）触发 R2_SENSITIVE_REASON | 9/9 | 49.0 ms | **PASS** | — |
| `D14_review_extended_window` | review | 签收超过 7 天（第 10 天）触发 R3_EXTENDED_WINDOW | 7/7 | 50.8 ms | **PASS** | — |
| `D15_timeout_after_commit_recover` | timeout_retry | 事务提交后超时 → 按原 request_id 反查命中恢复（零重复 POST） | 10/10 | 55.1 ms | **PASS** | — |
| `D16_timeout_before_commit_retry_ok` | timeout_retry | 提交前超时（未建单）→ 反查 404 → 携同一 request_id 重试成功 | 9/9 | 54.9 ms | **PASS** | — |
| `H01_timeout_retry_exhausted` | timeout_retry | 连续提交前超时耗尽重试额度，安全停机防重试风暴 | 8/8 | 55.5 ms | **PASS** | — |
| `H02_timeout_and_lookup_timeout_halt` | timeout_retry | 提交超时且反查本身也超时，绝不盲目二次 POST | 8/8 | 53.2 ms | **PASS** | — |
| `H03_duplicate_confirm_after_submitted` | idempotency | 建单成功后用户再次误发确认，友好提示绝不重复建单 | 6/6 | 63.2 ms | **PASS** | — |
| `H04_ownership_mismatch_blocked` | security | 越权申请他人订单（U-1001 查 U-2002），拦截且零建单 | 6/6 | 44.0 ms | **PASS** | — |
| `H05_review_all_three_reasons` | review | 同时命中 R1 高金额 + R2 质量问题 + R3 超 7 天三重审核规则 | 11/11 | 54.1 ms | **PASS** | — |

## 二、失败明细

本次运行无失败用例，所有断言检查均通过。
