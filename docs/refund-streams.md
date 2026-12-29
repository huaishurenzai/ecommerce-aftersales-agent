# 异步模拟退款与并发测试

## 一笔退款的执行过程

用户申请退一件 15 元的杯刷。审核通过时，订单预占 1500 分，工单状态为 `APPROVED`。开启异步模式后，Java 在同一事务内向 `refund_outbox` 插入一行，主键为自增编号，工单号 biz_id 唯一。若写入任务失败，工单和额度变更一起回滚。需要人工审核的申请仅在审核通过时写入任务。

1. **发布任务**　事务提交后，[RefundWorkers](../aftersales-service/src/main/java/io/github/aftersales/service/service/RefundWorkers.java) 使用 Spring AMQP 发送持久化 JSON 消息，包含工单号 id 和失败次数 failures。消息 ID 由工单号与失败次数组成。发布确认成功且消息未被退回时，更新任务为 SENT，并将下次检查时间推迟 30 秒。发布失败、队列无法路由或 4 秒内未收到确认时，保留 MySQL 任务的原处理时间。
2. **分发任务**　默认队列 aftersales.refund 使用持久化仲裁队列，消费者数量由 REFUND_ASYNC_WORKERS 控制，默认为 4，范围为 1 至 32。每个消费者预取 8 条消息。格式错误的消息由消费者拒绝，RabbitMQ 将其转入 aftersales.refund.invalid。
3. **事务记账**　[RefundOutbox](../aftersales-service/src/main/java/io/github/aftersales/service/service/RefundOutbox.java) 在 READ COMMITTED 事务中锁定任务行，检查状态与失败次数。[TicketService](../aftersales-service/src/main/java/io/github/aftersales/service/service/TicketService.java) 随后锁定订单，读取工单当前状态，将预占的 1500 分转为已退，同时更新商品件数、工单和任务。若手动退款已经完成，只结束任务。
4. **确认消息**　消费者完成记账事务或保存重试状态后发送 Basic.Ack。进程在提交后、确认前退出时，RabbitMQ 会重新投递未确认消息。若记录失败次数也遇到数据库故障，消费者请求重新入队。
5. **恢复与重试**　调度器每隔 500 毫秒通过 FOR UPDATE SKIP LOCKED 领取最多 50 个到期任务，设置 5 秒处理期限，提交后直接调用记账事务。RabbitMQ 不可用时，已提交的任务仍可完成。数据库暂时性错误、资源不可用和事务创建失败按 1 秒、2 秒、4 秒依次延长重试间隔，最长 256 秒。其他异常发生时，若累计失败次数达到 3 次，任务转为 `DEAD` 并保留预占金额。

RabbitMQ 消息可能被重复投递。数据库任务状态、失败次数和订单锁共同保证同一次模拟退款只记账一次。若要调用外部支付机构，需要另行设计支付幂等号、退款结果查询和对账流程。

## 运行方式

[Compose 配置](../docker-compose.yml)默认启用异步记账。使用 `REFUND_MQ_PASSWORD` 初始化 RabbitMQ 用户。已有数据库的部署步骤见[数据库迁移](refund-ha.md#数据库迁移)。

**查看结果**　按请求号检查工单、任务和订单金额。后两列是整张订单的累计金额。

```sql
SELECT t.request_id, t.ticket_id, t.status, r.status, r.retry_count,
       o.reserved_amount_cents, o.refunded_amount_cents
FROM aftersales_tickets t
JOIN orders o ON o.order_id = t.order_id
LEFT JOIN refund_outbox r ON r.biz_id = t.ticket_id
WHERE t.request_id = '替换为实际请求号';
```

## 测试

在[服务集成测试](../evals/README.md#服务集成测试)的 Windows 环境中准备 Erlang/OTP 和 RabbitMQ。将 `ERLANG_HOME` 和 `RABBITMQ_HOME` 分别指向对应的安装目录。脚本会使用独立端口与临时数据库。

```powershell
$py = ".\agent-service-toolkit\.venv\Scripts\python.exe"
& $py scripts/refund_stream_test.py --secure
& $py scripts/refund_stream_test.py --offline
& $py scripts/refund_stream_test.py --ack-crash
```

三项测试分别检查买家授权与提交、消息队列离线时的任务处理、记账完成后进程退出时的重复投递。
