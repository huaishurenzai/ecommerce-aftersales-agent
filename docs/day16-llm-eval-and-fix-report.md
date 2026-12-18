# 第 16 天复盘：真实模型代表案例评测、问题定位与修复

- **运行模型**：本机 `llama.cpp` 托管 `qwen2.5-0.5b-instruct`（OpenAI 兼容接口 `http://127.0.0.1:8090/v1`）
- **用例集**：`evals/cases/day16_llm_representative.json`（5 条口语化代表案例，专门触发 `_llm_extract_slots`）
- **原始运行记录**：
  - 修复前：`docs/day16-before-fix-report.md` / `.local/day16-before-fix.json`
  - 修复后：`docs/day16-after-fix-report.md` / `.local/day16-after-fix.json`

---

## 一、选定修复的实际问题（以 `L02` 为例）

### 1. 现象与工具调用证据
在 `L02_colloquial_reason_cracked`（口语化破损原因）中：
- **第 1 轮**：用户说 `“订单 ORD-20261201-001 的杯刷退 1 件”`，规则已精确锁定 `order_item_id=ITEM-001-C`（杯刷）、`quantity=1`，仅缺 `reason_code`。
- **第 2 轮**：用户补充 `“外壳摔裂了，根本用不了”`。规则未命中，触发 `_llm_extract_slots`。
- **模型原始输出**：
  ```python
  {'order_id': 'ORD-20261201-001', 'product_query': '杯子', 'quantity': 1, 'reason_code': 'DAMAGED', 'confirmed': None}
  ```
- **修复前结果**：虽然模型正确抽出了 `reason_code='DAMAGED'`，但顺带幻觉吐出了原文中根本不存在的 `product_query='杯子'`。`tool_trace` 中未触发 `create_aftersales_ticket`，最终回复退回为：
  > `在订单 ORD-20261201-001 中未找到与“杯子”匹配的商品，无法确定退款商品（未创建工单）。`

### 2. 根因归类：对话状态管理（而非工具参数或恢复逻辑）
- **不是恢复逻辑问题**：未进入提交与超时恢复阶段。
- **不是工具参数定义问题**：`get_order_detail` 与 `create_aftersales_ticket` 契约完全正常。
- **是对话状态（State Mutation）护栏缺失**：`extract_slots` 在合并 LLM 抽取结果时，未对实体字段做**原文对齐（Grounding Check）**。当 LLM 返回 `product_query='杯子'` 时，状态更新逻辑判断 `'杯子' not in '杯刷'`，直接**清空了上一轮已锁定的 `order_item_id`、`product_name` 和 `unit_price_cents`**，导致商品退回歧义/未找到态。

### 3. 修复方案
在 `agent-service-toolkit/src/agents/aftersales_agent/aftersales_agent.py` 中增加 LLM 抽取结果的原文对齐与已锁定槽位保护：
1. 新增 `_is_grounded_in_text(value, user_text)`（去空白、小写后校验是否真实出现在本轮用户输入中）。
2. LLM 返回的 `order_id` 与 `product_query` **必须**真实出现在本轮 `user_text` 中才采纳，否则丢弃并打 debug 日志。
3. LLM 返回的 `quantity`：若 `State` 中已有 `quantity` 且本轮 `user_text` 不含任何数字/中文数字，则忽略（防止误改已锁定数量并重置 `request_id`）。
4. 新增确定性防复发单测 `agent-service-toolkit/tests/agents/test_day16_llm_grounding.py`（直接注入上述幻觉 JSON，验证已锁定槽位不被覆盖且 `reason_code='DAMAGED'` 正常采纳）。

---

## 二、修复前后对比

| 用例 ID | 修复前（通过项 / 阶段） | 修复后（通过项 / 阶段） | 变化说明 |
| :--- | :--- | :--- | :--- |
| `L01_colloquial_vague_start` | `0/5` (`collecting`，未建单) | `7/8` (`submitted`，已建单 ¥60) | 成功走完建单；剩余 1 项失败为 0.5B 将“不太满意”抽成 `QUALITY_ISSUE`（触发审核）而非 `DISLIKED` |
| `L02_colloquial_reason_cracked` | `0/3` (`clarifying`，报错未找到“杯子”) | `5/8` (`submitted`，成功保留“杯刷”并建单 ¥15) | **核心状态污染 Bug 已消除**；剩余 3 项为 0.5B 本次采样将“外壳摔裂了”判成 `WRONG_ITEM` 而非 `DAMAGED` |
| `L03_colloquial_confirm_phrase` | `6/6` (`submitted`) | `6/6` (`submitted`) | 保持通过 |
| `L04_colloquial_single_turn_mixed` | `0/3` (`collecting`) | `0/3` (`confirming`) | 已知限制：规则部分命中时跳过 LLM 补抽，且 0.5B 对“裂纹”判成 `DISLIKED` |
| `L05_colloquial_timeout_recovery` | `0/7` (`confirming`) | `0/7` (`confirming`) | 已知限制：0.5B 对“行，就这么退吧”未输出 `confirmed=true` |
| 防复发单测 `test_day16_llm_grounding.py` | — | **PASS** | 确定性验证幻觉 `order_id/product_query/quantity` 均被拦截 |

> **关键结论**：通过这次修复，我们把**工程层面的对话状态 Bug**（LLM 幻觉污染已锁定槽位，已通过 Grounding 护栏根治）与**超小模型（0.5B）的语义分类/采样随机性边界**（同一句“摔裂”在两次采样中分别输出 `DAMAGED` 与 `WRONG_ITEM`）清晰区分开来，避免盲目靠堆砌正则或更换测试用例掩盖真实架构问题。
