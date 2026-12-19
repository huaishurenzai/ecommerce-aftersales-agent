# 异步模拟退款与并发测试

## 一笔退款的执行过程

用户申请退一件 15 元的杯刷。审核通过时，订单预占 1500 分，工单状态为 `APPROVED`。开启异步模式后，Java 在同一事务内向 `refund_outbox` 插入一行，主键为工单号。若写入任务失败，工单和额度变更一起回滚。需要人工审核的申请仅在审核通过时写入任务。

1. **发布任务**　[RefundWorkers](../aftersales-service/src/main/java/io/github/aftersales/service/service/RefundWorkers.java) 每隔 500 毫秒使用 `FOR UPDATE SKIP LOCKED` 领取最多 50 个到期任务，将下次可投递时间设为 5 秒后。事务提交后以 `XADD` 发送工单号和失败次数。发送成功后将下次投递时间推迟 60 秒。Redis 不可用时，已提交的任务保留在数据库中。使用此处的 Compose 配置时还会启用[新申请限流](refund-concurrency.md)，Redis 不可用时新请求返回 HTTP 503。已发送的任务若一直未完成，到期后允许再次投递。
2. **并发消费**　一个固定大小的调度线程池运行一个发布与接管任务和四个消费任务。消费者使用不同名称加入同一 Redis Streams 消费组，每次通过 `XREADGROUP` 获取最多 8 条新消息，每次处理完再等待 200 毫秒。工作线程数量由 `REFUND_ASYNC_WORKERS` 控制，范围为 1 至 32。
3. **事务记账**　[RefundOutbox](../aftersales-service/src/main/java/io/github/aftersales/service/service/RefundOutbox.java) 在 READ COMMITTED 事务中锁定任务行，检查状态与失败次数。[TicketService](../aftersales-service/src/main/java/io/github/aftersales/service/service/TicketService.java) 随后锁定订单，读取工单当前状态，将预占的 1500 分转为已退，同时更新商品件数、工单和任务。若手动退款已经完成，只结束任务。
4. **确认消息**　事务提交后执行 `XACK`，再从专用 Stream 删除该条记录。若进程在提交后、确认前退出，下一次处理会看到任务已经完成。这个 Stream 由一个消费组独占。
5. **恢复与重试**　通过 `XPENDING` 检查未确认消息，使用 `XCLAIM` 接管空闲至少 10 秒的消息。业务执行失败后回滚记账事务，另行记录失败次数。前两次分别等待 1 秒和 2 秒，第三次失败转为 `FAILED` 并保留预占金额。若记录失败次数时数据库也不可用，原消息会保持未确认状态。

Redis 消息可能被重复投递。数据库任务状态、失败次数和订单锁共同保证同一次模拟退款只记账一次。若要调用外部支付机构，需要另行设计支付幂等号、退款结果查询和对账流程。

## 运行方式

默认保留人工触发模拟退款的方式。启动异步模式后，新通过审核的工单会自动完成模拟退款。启动前已处于 APPROVED 的历史工单不会自动补发任务。

**本地启动**　在 [README](../README.md) 的本机 Java 启动步骤之前，启动专用 Redis 实例，并在同一个 PowerShell 窗口设置以下变量。使用 local 配置时应用启动会创建任务表。

```powershell
$env:REFUND_ASYNC_ENABLED = 'true'
$env:REFUND_ASYNC_REDIS_URI = 'redis://127.0.0.1:6379'
$env:REFUND_ASYNC_WORKERS = '4'
```

**容器启动**　按 README 准备 .env 后，在仓库根目录执行下列命令。Redis 仅在 Compose 内部网络中使用。

```powershell
docker compose -f docker-compose.yml -f docker-compose.refund.yml up -d --build
```

**查看结果**　按请求号检查工单、任务和订单金额。后两列是整张订单的累计金额。

```sql
SELECT t.request_id, t.ticket_id, t.status, r.state, r.failures,
       o.reserved_amount_cents, o.refunded_amount_cents
FROM aftersales_tickets t
JOIN orders o ON o.order_id = t.order_id
LEFT JOIN refund_outbox r ON r.ticket_id = t.ticket_id
WHERE t.request_id = '替换为实际请求号';
```

失败任务应先确认原因和当前工单状态。在独立演示库中消除故障后，执行以下语句允许再尝试一次，保留历史失败次数。

```sql
UPDATE refund_outbox SET state='READY', next_send_ms=0
WHERE ticket_id='替换为实际工单号' AND state='FAILED';
```

## 独立复现实验

使用 JDK 17、MySQL 8.0.33、Redis 5 或更新版本、Python 3.12。将 mysqld 加入 PATH，设置 JAVA_HOME。脚本会在项目 .local 下创建临时数据库，通过本机随机端口启动服务，在结束时关闭临时实例并清理测试数据。

```powershell
Push-Location aftersales-service
.\mvnw.cmd -B package
Pop-Location
python -m pip install --target .local/async-libs redis==5.2.1 pymysql==1.1.2 requests
$env:REDIS_SERVER = (Resolve-Path .local/redis-server-5.0.14.1-windows-amd64.exe).Path
$env:NO_PROXY = 'localhost,127.0.0.1'
python scripts/refund_stream_test.py
python scripts/refund_stream_test.py --ack-crash
```

上面的 Redis 路径对应本机测试程序。其他环境可将 REDIS_SERVER 指向自己的 redis-server 可执行文件。测试结果写入 `.local/stream-result.json`。测试逻辑见 [refund_stream_test.py](../scripts/refund_stream_test.py)。

## 本机实测

Java 的 26 项测试全部通过。下表来自独立的 MySQL 8.0.33 和 Redis 5.0.14.1 集成测试。

| 场景 | 验证结果 |
| --- | --- |
| 任务表拒绝插入 | 工单、订单预占金额和商品预占件数均未增加 |
| Redis 尚未启动 | 审核通过的任务保留在数据库，Redis 启动后完成处理 |
| 人工审核与手动退款 | 待审核和拒绝状态未生成任务，已手动退款的工单未重复记账 |
| 消费者读取后退出 | 接管未确认消息后完成退款，最终待确认消息为 0 |
| 数据库提交后、Redis 收到 XACK 前终止 Java 消费进程 | 重启后待确认消息从 1 条降至 0 条，已退金额只增加一次，共 1,500 分 |
| 同一已完成任务再投递 16 次 | 已退总金额保持 140 元，对应 15、65、60 元三笔业务 |
| 触发器阻止退款更新 | 三次失败后保留 15 元预占，撤销故障后人工重试成功 |
| 100 个客户端线程同时申请同一订单的 2 件商品 | 2 笔成功，98 笔返回 HTTP 409 和额度不足，最终预占 2 件、30 元 |
| 独立连接持有订单写锁，100 个线程重复提交同一笔已建单请求 | 全部返回 HTTP 200 和原工单号，订单预占金额保持不变 |
| 20 个客户端线程，4 个消费者，200 张独立订单 | 200 张工单全部完成，每张订单已退 1500 分，预占归零 |

200 张独立订单的创建接口吞吐量为 **99.33 次/秒**，客户端耗时 P50 为 **138.84 毫秒**，P95 为 **392.25 毫秒**。从开始提交到查询确认全部模拟退款完成共 **5.25 秒**。吞吐量按 200 次创建请求除以客户端提交阶段的总时间计算，P95 取排序后的第 190 个请求耗时。同一订单竞争测试使用线程屏障同步发起请求，独立于这组吞吐量测试。

## 面试练习

### 为什么引入 Redis Streams？为什么还要保留 MySQL 任务表？

审核完成后先留下一份待办记录，再通知工作线程。如果只有通知，服务进程可能在数据库提交之后、通知发出之前退出。

**实现要点**　事务内记录任务，事务外发送。消费组分配消息，未确认列表支持接管，数据库状态处理重复投递。

**面试回答**　我把审核结果和退款任务放在同一个 MySQL 事务里，解决数据库已提交但任务没有发出去的问题。Redis Streams 负责在多个消费者之间分配工作。即使 Redis 暂时不可用，任务也可以重新投递。当前只有一个退款消费组，暂时没有多个下游独立回放历史事件的需求，所以没有再引入 Kafka。

### 已有行锁，为什么还需要线程池？

行锁控制哪些申请必须排队，线程池决定可以同时处理多少份工作。

**实现要点**　不同订单可以并行执行，同一订单的额度变更依次执行。同一任务的重复消息会先竞争任务行锁。增加消费者还会占用更多数据库连接。

**面试回答**　我用四个消费任务处理不同订单。对同一订单，同一时刻只允许一个事务更改额度。我会分别测不同订单的吞吐量和同一订单的锁等待，再决定是否增加线程。当前四个消费者是实验配置，尚未比较不同线程数的性能。

### 如何证明消息重复时没有重复退款？

同一份任务通知可以到达多次，最终要核对实际记账金额。

**实现要点**　确认消息前提交事务，消费时检查任务状态与尝试次数。业务回滚后才记录失败次数，历史消息不能重复消耗新一轮重试机会。

**面试回答**　“我选择在数据库已经记账、Redis 还没收到确认的时刻终止进程。这时重启后一定要处理未确认的消息，但不能再增加退款金额。消费者在事务中检查任务状态，发现已经完成就跳过记账，继续确认消息。测试里我用数据库触发器统计金额变化次数，恢复前后都只有一次 15 元退款。”

### 如何复现提交后退出

单独运行上面的 `--ack-crash` 命令。[本地测试代理](../scripts/refund_ack_test.py) 仅转发临时 Java 进程到独立 Redis 的连接。收到 XACK 后暂停转发，测试脚本通过另一条直连检查 Redis 消费组与 MySQL。

1. 确认任务为 DONE、工单为 REFUNDED、预占归零、累计已退 1,500 分，待确认消息中有当前工单。
2. 终止该测试进程，保留原 MySQL 和 Redis。确认仍有一条待确认消息，再启动直连 Redis 的新 Java 进程。
3. 等待接管完成，检查消费组待确认数量和流长度均为零。再次核对工单和金额，并确认审计表中只有一条非零金额变化。

该实验覆盖本地模拟记账。外部支付接口需要以渠道退款单号处理重试，并单独核对渠道结果。
