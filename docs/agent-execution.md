# 售后 Agent 工作流与回归评测

## 单轮请求

独立退款 API 每次调用图时创建 TurnBudget。模型和工具的调用上限分别为 3 次和 8 次，失败也计入次数，两类调用共享 20 秒的等待期限。该期限约束外部调用，服务初始化、排队和数据库写入等耗时另计。模型调用次数按应用调用 ainvoke 统计。模型供应商 SDK 的内部重试不单独计数。

route_turn 先检查账号、输入长度、会话指令和咨询意图。订单查询与政策咨询同时出现时，LangGraph 在同一执行步骤调度 order_inquiry 与 policy_inquiry。两者各写一个独立字段，merge_inquiry 汇总一次并清空中间结果。查额度时仍按顺序获取订单明细和退款历史，订单归属不符立即停止。政策获取超时不影响已核实的订单信息。订单金额无法核实时仍可提供有依据的政策答复。

申请流程由 extract_slots、lookup_order_and_item、ask_clarification 和 handle_confirmation 处理。提交结果不确定时，recover_submit 按原请求号反查，确认未建单后才允许 submit_ticket 重试。额度、权限和幂等条件仍由 Java 服务校验。remember_turn 只在本轮结束时更新会话记忆。

## 工具权限

| 节点 | 允许调用的 MCP 工具 |
| --- | --- |
| lookup_order_and_item | list_user_orders、get_order_detail、get_order_refund_history |
| order_inquiry | get_order_detail、get_order_refund_history、get_refund_diagnosis |
| policy_inquiry | get_partial_refund_rules |
| handle_confirmation | get_partial_refund_rules |
| submit_ticket | create_aftersales_ticket |
| recover_submit | get_ticket_by_request_id |

其余节点禁止直接使用工具。节点检查、账号和申请参数校验在独立 FastAPI 入口的 ScopedTools 中执行。直接构建测试图时需要显式注入 ScopedTools 和 turn_budget 才有同样的限制。

## 验证

按照[测试说明](../evals/README.md)配置本地环境。测试用例覆盖节点权限、外部调用次数、并行查询超时和提交结果查询。使用 [refund_trace.py](../scripts/refund_trace.py) 可汇总退款服务日志中的外部调用耗时、工具执行结果和模型用量。
