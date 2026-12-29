# 退款并发控制与 MySQL 实验

## 两名客服同时审核

工单详情返回 `version`。客服读取待审核工单后，向 `POST /api/tickets/{ticketId}/review` 发送以下请求。

```json
{"decision":"APPROVE","reviewer":"agent-01","version":0}
```

[TicketService](../aftersales-service/src/main/java/io/github/aftersales/service/service/TicketService.java) 在更新条件中同时检查工单号、待审核状态及版本号。只有更新成功的事务可以创建退款任务或释放预占额度。另一名客服收到 HTTP 409 后应重新读取工单。旧客户端未传版本号时使用服务端本次读取的版本，无法识别页面打开以来的全部变化。

审核通过后创建退款任务，拒绝申请时释放商品件数和订单金额。操作员须使用独立的审核密钥，详见[退款授权](refund-review.md)。

## 订单额度与请求编号

[TicketService](../aftersales-service/src/main/java/io/github/aftersales/service/service/TicketService.java) 在建单事务内检查可退金额与件数。默认先锁定订单，再锁定商品明细。将 `REFUND_CAS` 设为 `true` 可使用条件更新，发生并发冲突时应重新读取可退额度。

同一申请使用唯一的 `request_id`。提交结果不确定时先按该编号查询工单。一次性交易凭据只能核销一次。审核通过后，退款任务与订单记账的关系见[任务处理](refund-streams.md)。

## 数据库迁移与测试

已有数据库先用 `SHOW CREATE TABLE aftersales_tickets` 检查表结构。若该表包含 `idx_tickets_order_id` 且缺少 `version` 字段，在备份并暂停写入后执行一次[迁移脚本](../scripts/migrations/refund-concurrency.sql)。新库直接使用[初始化脚本](../scripts/init-db/)。

在[集成测试环境](../evals/README.md#服务集成测试)中执行 `scripts/refund_stream_test.py --boost` 检查两个 Java 实例的并发审核，执行 `scripts/refund_stream_test.py --cas` 验证条件更新。两项测试需要本机 RabbitMQ 与 Erlang/OTP。
