# 退款并发控制与 MySQL 实验

## 两名客服同时审核

工单详情返回 `version`。客服读取待审核工单后，向 `POST /api/tickets/{ticketId}/review` 发送以下请求。

```json
{"decision":"APPROVE","reviewer":"agent-01","version":0}
```

[TicketService](../aftersales-service/src/main/java/io/github/aftersales/service/service/TicketService.java) 在更新条件中同时检查工单号、待审核状态及版本号。只有更新成功的事务可以创建退款任务或释放预占额度。另一名客服收到 HTTP 409 后应重新读取工单。旧客户端未传版本号时使用服务端本次读取的版本，无法识别页面打开以来的全部变化。

通过审核只变更工单和任务。拒绝审核还要释放商品件数和订单金额，因此先锁定订单。两实例测试中，错误版本 8 被拒绝。两名客服并发提交版本 0，分别收到 200 和 409。审核后版本为 1，模拟退款后为 2。隔离的 Redis 实例记录一次 XADD。

## 数据库如何处理并发读写

[实验脚本](../scripts/boost_checks.py) 在独立的 InnoDB 表中设置初值 0。连接 A 开启事务并执行普通 SELECT，连接 B 将值更新为 1 并提交。连接 A 依次执行相同 SELECT 和 SELECT FOR UPDATE。

| 隔离级别 | 首次普通读 | B 提交后普通读 | 加锁读 |
| --- | ---: | ---: | ---: |
| REPEATABLE READ | 0 | 0 | 1 |
| READ COMMITTED | 0 | 1 | 1 |

在可重复读下，第一次一致性读建立快照，后续普通查询复用快照。读已提交下，每次一致性读建立新快照。加锁读读取当前记录。工单的 version 是应用维护的并发更新条件，与 InnoDB 内部管理的行版本各有用途。

同一计数行共执行 80 次增量更新。单线程下两种方案都无重试。8 个线程下，一次本地运行中，先锁行再更新耗时 304 ms，按旧值条件更新耗时 354 ms，发生 428 次重试。计时包含连接与线程开销。热点退款额度还涉及商品件数和订单总额两项约束，所以这里保留订单行锁。人工审核冲突需要客服重新判断，服务端直接返回冲突。

## 重放、限流和缓存

- 100 个客户端线程争抢同一订单的 2 件商品，2 笔申请成功，98 笔额度冲突。另一个连接持续持有订单写锁时，100 次已提交请求重放全部返回同一工单。在事务外先按请求号查重，校验参数摘要。未命中时再进入事务，锁定订单并复查。
- [RefundTraffic](../aftersales-service/src/main/java/io/github/aftersales/service/service/RefundTraffic.java) 使用 Redis TIME、Lua 和有序集合，按用户统计最近 60 秒内不同的新请求号。启用后默认上限为 30，可用 REFUND_TRAFFIC_LIMIT 修改。测试设为 2，已有 1 个请求时，两实例收到 16 个新请求，15 个返回 429，1 个成功。已提交请求仍能重放。新请求进入业务事务前计入窗口，业务校验失败也占用名额。Redis 故障时新请求返回 503。
- 查询退款历史先检查用户归属，再从 Caffeine 或 Redis 获取商品名称。进程内缓存最多 2048 个订单，保留 30 秒，Redis 保留 300 秒。缓存不可用时查询数据库。测试先读取空历史，再新建工单并从另一实例查询，验证商品名称命中缓存且新工单可见。金额、件数和状态均直接查询数据库。

## 任务分配与查询计划

两个调度实例每 500 ms 使用 FOR UPDATE SKIP LOCKED 领取最多 50 个到期任务。短事务将下次可投递时间设为 5 秒后，提交后才访问 Redis。XADD 成功后按租约到期时间及失败次数更新重发时间。租约到期允许重新投递，消费端检查任务状态。

实测锁定第一条待投递任务时，第二条先完成。释放行锁后第一条也完成。两次重复投递后已退金额仍为 120 元。另一次实验在记账提交后、XACK 前终止消费者，重启后待确认数量从 1 降到 0，已退金额仅增加 15 元。这里测试的是本地模拟记账。

另外一组测试使用 20 个客户端线程、4 个消费者和 200 张独立订单，建单请求 P95 为 261.95 ms，200 张工单均完成模拟退款。该组测试关闭了缓存和限流，单独验证异步执行。涉及真实支付时需要将外部调用放在数据库事务之外，使用渠道幂等号和结果反查处理超时。

退款历史按 order_id 过滤，再按 created_at 和 ticket_id 升序排列。实验从实际工单表复制表结构，写入 1000 条数据，50 个订单各占 20 条。EXPLAIN ANALYZE 显示两次均返回 20 行，单列索引需要额外排序，联合索引直接按序读取。排查慢查询时需要同时检查扫描行数、排序和锁等待。

## 运行方法

全新数据库使用初始化脚本。已有数据库先检查 SHOW CREATE TABLE aftersales_tickets，旧表包含 idx_tickets_order_id 且尚无 version 时执行一次[迁移脚本](../scripts/migrations/refund-concurrency.sql)。Redis 部署配置见 [Compose](../docker-compose.refund.yml)，单独启动 Java 时可设置 REFUND_TRAFFIC_ENABLED=true 和 REFUND_ASYNC_REDIS_URI。

在项目根目录使用 JDK 17、MySQL 8 的 mysqld、Redis 及已安装 pymysql、redis、requests 的 Python 环境。脚本使用临时数据库，按顺序执行。

```powershell
Set-Location aftersales-service
.\mvnw.cmd package
Set-Location ..
$env:REDIS_SERVER = (Resolve-Path .local/redis-server-5.0.14.1-windows-amd64.exe).Path
$python = '.\agent-service-toolkit\.venv\Scripts\python.exe'
& $python scripts/refund_stream_test.py --boost
& $python scripts/refund_stream_test.py --ack-crash
& $python scripts/refund_stream_test.py
```
