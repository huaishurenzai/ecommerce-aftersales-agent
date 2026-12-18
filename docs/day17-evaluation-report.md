# 第 17 天正式评测报告：修复后回归、预留集与关键断言复核

## 一、运行条件

| 项目 | 配置 / 版本 |
| :--- | :--- |
| **评测时间** | 2026-12-18 13:05 ~ 13:09 (Asia/Shanghai) |
| **Python / 框架** | Python `3.12.1`，LangGraph `1.2.16`，`langchain-core` `1.6.12`，FastAPI `0.143.5`，`mcp` `1.30.0`，`httpx` `0.28.1` |
| **沙箱隔离** | 每条用例独立 `SandboxBackend` + 独立 `MemorySaver` + 独立 `thread_id` / `trace_id`，签收时间采用相对天数（零时间漂移） |
| **确定性回归模式** | `disable_llm_extraction=True`（验证状态机、确认门禁、金额账本、审核规则、幂等与超时恢复） |
| **真实模型对照模式** | `--use-llm`，本机 `llama.cpp` 托管 `qwen2.5-0.5b-instruct`（`http://127.0.0.1:8090/v1`） |
| **本次评测对应修复** | 第 16 天在 `extract_slots` 中新增 LLM 实体抽取「原文对齐（Grounding Check）与已锁定槽位保护」护栏 |

---

## 二、总体通过情况

| 测试套件 | 用例/检查数 | 通过 | 失败 | 通过率 | 说明 |
| :--- | :---: | :---: | :---: | :---: | :--- |
| `evals/cases/day15_dev.json`（确定性回归集） | 16 条（142 checks） | 16 | 0 | **100%** | 零回归，全链路稳定 |
| `evals/cases/day15_holdout.json`（预留最终验证集） | 5 条（39 checks） | 5 | 0 | **100%** | 覆盖重试耗尽、反查超时、重复确认、越权、三重审核 |
| `tests/agents/test_day16_llm_grounding.py`（防复发单测） | 1 条 | 1 | 0 | **100%** | 注入真实幻觉 JSON，验证已锁定槽位完好 |
| `evals/test_runner_failure_reporting.py`（运行器自检） | 1 条 | 1 | 0 | **100%** | 验证软断言多错定位与用例间数据隔离 |
| `evals/cases/day16_llm_representative.json`（真实 0.5B 模型） | 5 条 | 1 | 4 | 20% | `L01`/`L02` 均已打通建单，剩余失败为 0.5B 语义分类边界（见第四节） |

---

## 三、三大关键断言维度专项复核（`dev` + `holdout` 共 21 条 / 181 checks）

| 断言维度 | 覆盖的检查项 | `dev`（16 条） | `holdout`（5 条） | 合计 | 通过率 |
| :--- | :--- | :---: | :---: | :---: | :---: |
| **金额与额度** | `ticket.refund_amount_cents`、`ticket.quantity`、`order_quota.*`、`item_quota.*` | 59 / 59 | 11 / 11 | **70 / 70** | **100%** |
| **审批与审核规则** | `ticket.status`、`ticket.review_required`、`ticket.review_reason_contains`（R1/R2/R3） | 19 / 19 | 5 / 5 | **24 / 24** | **100%** |
| **幂等与超时恢复** | `ticket_count`、`total_ticket_count`、`tool_calls.create_count/lookup_count/same_request_id`、`recovery_action` | 32 / 32 | 15 / 15 | **47 / 47** | **100%** |
| **状态与回复** | `final_stage`、`reply_contains`、`ticket.order_item_id` | 32 / 32 | 8 / 8 | **40 / 40** | **100%** |
| **总计** | — | **142 / 142** | **39 / 39** | **181 / 181** | **100%** |

> 复核结论：第 16 天增加的 Grounding 护栏未对任何金额计算、审批规则、幂等性或超时恢复路径产生负面副作用；所有预留集（`holdout`）高风险边界用例全部通过。

---

## 四、修复前后的案例变化对比

### 1. 确定性回归与预留集（`day15_dev` + `day15_holdout`）

| 集合 | 修复前（Day 15） | 修复后（Day 17） | 变化 |
| :--- | :---: | :---: | :--- |
| `day15_dev`（16 条） | 16 / 16 | 16 / 16 | 无退化 |
| `day15_holdout`（5 条） | 5 / 5 | 5 / 5 | 无退化 |

### 2. 真实模型代表案例（`qwen2.5-0.5b-instruct`，`day16_llm_representative.json`）

| 用例 ID | 修复前（`day16-before-fix`） | 修复后（`day16-after-fix`） | 变化与归因 |
| :--- | :--- | :--- | :--- |
| `L01_colloquial_vague_start` | `0/5`（卡在 `collecting`，未建单） | **`7/8`**（`submitted`，成功建单 ¥60） | **显著改善**：成功完成查单→消歧→建单；仅 1 项失败因 0.5B 将“不太满意”判成 `QUALITY_ISSUE` 而非 `DISLIKED` |
| `L02_colloquial_reason_cracked` | `0/3`（卡在 `clarifying`，报错未找到“杯子”） | **`5/8`**（`submitted`，成功保留“杯刷”并建单 ¥15） | **核心 Bug 修复**：幻觉 `product_query='杯子'` 被拦截，已锁定商品不再被清空；剩余 3 项因 0.5B 本次采样将“摔裂”判成 `WRONG_ITEM` 而非 `DAMAGED` |
| `L03_colloquial_confirm_phrase` | `6/6`（`submitted`） | `6/6`（`submitted`） | 保持通过 |
| `L04_colloquial_single_turn_mixed` | `0/3`（`collecting`） | `0/3`（`confirming`） | 已知限制：规则部分命中时跳过 LLM 补抽，且 0.5B 对“裂纹”判成 `DISLIKED` |
| `L05_colloquial_timeout_recovery` | `0/7`（`confirming`） | `0/7`（`confirming`） | 已知限制：0.5B 对“行，就这么退吧”未输出 `confirmed=true` |

---

## 五、已知限制与后续建议

1. **0.5B 超小模型语义边界与随机性**：在 `L01` / `L02` / `L04` / `L05` 中，本机 `qwen2.5-0.5b-instruct` 对“裂纹/摔裂/不太满意/就这么退吧”等口语表达存在分类不稳定（同一句“摔裂”两次采样分别输出 `DAMAGED` 与 `WRONG_ITEM`）。线上或更高精度演示建议切换 7B+ 模型并将抽取温度设为 `0`。
2. **规则部分命中时的 LLM 补抽**：当前 `extract_slots` 仅在规则未命中任何槽位（`not has_any_slot_change`）时触发 LLM；若用户在单轮里同时给出订单号/商品/数量与冷门口语原因（如 `L04`），可按需扩展为“仅对仍缺失的槽位触发 LLM 补抽”。
