# 第 13 天实测报告：超时恢复三端联调与并发测试（真实 MySQL）

- **测试时间**：2026-12-18 12:27 ~ 12:29 (Asia/Shanghai)
- **数据库**：MySQL `8.0.33`（`127.0.0.1:3307`，库名 `aftersales`，数据目录 `.local/mysql`）
- **Java 服务**：Spring Boot `3.5.16` + MyBatis-Plus `3.5.19`（JDK `17.0.21.1+2`，监听 `127.0.0.1:8081`）
- **Python / MCP**：`agent-service-toolkit/.venv`（LangGraph `aftersales_agent` + FastMCP stdio 子进程 `aftersales_mcp_server.py`）

---

## 一、可独立重跑脚本清单

| 脚本 | 职责 | 每次运行是否自动重置 MySQL 数据 |
| :--- | :--- | :---: |
| `scripts/day13_common.py` | MySQL CLI 重置/快照查询、无代理 HTTP `POST /api/tickets` | — |
| `scripts/day13_timeout_recovery_demo.py` | 真实 Agent → MCP Server → Java → MySQL 超时恢复演示与三端日志顺序断言 | 是 |
| `scripts/day13_concurrency_same_request.py` | 并发测试 A：同一 `request_id` 同内容幂等重放（A1）与异内容冲突（A2） | 是 |
| `scripts/day13_concurrency_quota_race.py` | 并发测试 B：不同 `request_id` 并发竞争同一订单/商品额度（防超退） | 是 |

### 快速重跑命令（在仓库根目录）

```powershell
# 1. 启动 MySQL 3307
$mysqlData = (Resolve-Path .local/mysql).Path
mysqld --no-defaults --console --bind-address=127.0.0.1 --port=3307 --mysqlx=OFF "--datadir=$mysqlData"

# 2A. 跑超时恢复演示前：启动 Java（开启 local,demo，提交后延迟 2500ms）
$env:SPRING_PROFILES_ACTIVE = 'local,demo'
$env:AFTERSALES_DEMO_POST_COMMIT_DELAY_MS = '2500'
$env:AFTERSALES_DB_PASSWORD = (Get-Content .local/mysql-password.txt -Raw).Trim()
& "$env:JAVA_HOME\bin\java.exe" "-Dfile.encoding=UTF-8" -jar aftersales-service\target\aftersales-service-0.0.1-SNAPSHOT.jar

.\agent-service-toolkit\.venv\Scripts\python.exe scripts/day13_timeout_recovery_demo.py --rounds 2 --mcp-timeout 0.6 --post-wait 2.5

# 2B. 跑并发测试前：启动 Java（仅 local，延迟 0ms）
$env:SPRING_PROFILES_ACTIVE = 'local'
$env:AFTERSALES_DEMO_POST_COMMIT_DELAY_MS = '0'
$env:AFTERSALES_DB_PASSWORD = (Get-Content .local/mysql-password.txt -Raw).Trim()
& "$env:JAVA_HOME\bin\java.exe" "-Dfile.encoding=UTF-8" -jar aftersales-service\target\aftersales-service-0.0.1-SNAPSHOT.jar

.\agent-service-toolkit\.venv\Scripts\python.exe scripts/day13_concurrency_same_request.py --concurrency 10 --rounds 3
.\agent-service-toolkit\.venv\Scripts\python.exe scripts/day13_concurrency_quota_race.py --concurrency 10 --rounds 3
```

---

## 二、真实三端超时恢复演示结果

配置：Java `SPRING_PROFILES_ACTIVE=local,demo`（`post-commit-delay-ms=2500`），MCP Server `timeout=0.6s`，目标订单 `ORD-20261201-001` 商品 `ITEM-001-C`（杯刷，单价 ¥15，退 1 件）。

| 轮次 | `traceId` | `requestId` | `ticketId` | 恢复动作 | 端到端耗时 | MySQL 工单数 | 订单预占（分） | 明细预占件数 | 日志顺序断言 |
| :---: | :--- | :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| 1 | `trc-d13-5ef1518b49` | `req-85bdedd7f4f9` | `TKT-20261218-B14D0328` | `RECOVERED_BY_LOOKUP` | 6804 ms | 1 | 1500 | 1 | PASS（19 条） |
| 2 | `trc-d13-e0f3dda7ae` | `req-7d8a4335f889` | `TKT-20261218-4348A742` | `RECOVERED_BY_LOOKUP` | 6251 ms | 1 | 1500 | 1 | PASS（19 条） |

### 第 2 轮完整三端合并日志实录（按毫秒时间戳排序，同一 `traceId=trc-d13-e0f3dda7ae`）

```text
2026-12-18 12:28:33.032 INFO  [mcp-server] aftersales_mcp_server - [traceId=trc-d13-e0f3dda7ae] MCP -> Java GET /api/orders/ORD-20261201-001 (timeout=0.60s)
2026-12-18 12:28:34.538 INFO  [mcp-server] aftersales_mcp_server - [traceId=trc-d13-e0f3dda7ae] MCP <- Java GET /api/orders/ORD-20261201-001 httpStatus=200 status=ok
2026-12-18 12:28:34.562 INFO  [agent] agents.aftersales_agent.aftersales_agent - [traceId=trc-d13-e0f3dda7ae] handle_confirmation prepared requestId=req-7d8a4335f889 orderId=ORD-20261201-001
2026-12-18 12:28:34.565 INFO  [mcp-server] aftersales_mcp_server - [traceId=trc-d13-e0f3dda7ae] MCP -> Java GET /api/rules/partial-refund (timeout=0.60s)
2026-12-18 12:28:34.572 INFO  [mcp-server] aftersales_mcp_server - [traceId=trc-d13-e0f3dda7ae] MCP <- Java GET /api/rules/partial-refund httpStatus=200 status=ok
2026-12-18 12:28:34.586 INFO  [agent] agents.aftersales_agent.aftersales_agent - [traceId=trc-d13-e0f3dda7ae] submit_ticket requestId=req-7d8a4335f889 orderId=ORD-20261201-001 retry=0
2026-12-18 12:28:34.589 INFO  [mcp-server] aftersales_mcp_server - [traceId=trc-d13-e0f3dda7ae] MCP -> Java POST /api/tickets (timeout=0.60s)
2026-12-18 12:28:34.594 INFO  [java] [traceId=trc-d13-e0f3dda7ae] [http-nio-127.0.0.1-8081-exec-10] i.g.a.service.service.TicketService - Received create_ticket requestId=req-7d8a4335f889 userId=U-1001 orderId=ORD-20261201-001 orderItemId=ITEM-001-C qty=1 reasonCode=WRONG_ITEM
2026-12-18 12:28:34.633 INFO  [java] [traceId=trc-d13-e0f3dda7ae] [http-nio-127.0.0.1-8081-exec-10] i.g.a.service.service.TicketService - Transaction COMMITTED create_ticket ticketId=TKT-20261218-4348A742 requestId=req-7d8a4335f889 orderId=ORD-20261201-001 status=APPROVED amountCents=1500 idempotentReplay=false
2026-12-18 12:28:34.633 WARN  [java] [traceId=trc-d13-e0f3dda7ae] [http-nio-127.0.0.1-8081-exec-10] i.g.a.service.service.TicketService - Injecting post-commit response delay 2500ms ticketId=TKT-20261218-4348A742 requestId=req-7d8a4335f889
2026-12-18 12:28:35.206 WARNING [mcp-server] aftersales_mcp_server - [traceId=trc-d13-e0f3dda7ae] MCP timeout waiting for Java POST /api/tickets (timeout=0.60s)
2026-12-18 12:28:35.214 WARNING [agent] agents.aftersales_agent.aftersales_agent - [traceId=trc-d13-e0f3dda7ae] submit_ticket uncertain (TOOL_TIMEOUT), routing to recover_submit for requestId=req-7d8a4335f889 (retry=0)
2026-12-18 12:28:35.217 INFO  [agent] agents.aftersales_agent.aftersales_agent - [traceId=trc-d13-e0f3dda7ae] recover_submit: querying ticket by original requestId=req-7d8a4335f889 (retry=0/1)
2026-12-18 12:28:35.220 INFO  [mcp-server] aftersales_mcp_server - [traceId=trc-d13-e0f3dda7ae] MCP -> Java GET /api/tickets/by-request/req-7d8a4335f889 (timeout=0.60s)
2026-12-18 12:28:35.226 INFO  [java] [traceId=trc-d13-e0f3dda7ae] [http-nio-127.0.0.1-8081-exec-1] i.g.a.service.service.TicketService - Lookup ticket by requestId=req-7d8a4335f889
2026-12-18 12:28:35.241 INFO  [java] [traceId=trc-d13-e0f3dda7ae] [http-nio-127.0.0.1-8081-exec-1] i.g.a.service.service.TicketService - Lookup ticket hit ticketId=TKT-20261218-4348A742 requestId=req-7d8a4335f889 status=APPROVED
2026-12-18 12:28:35.246 INFO  [mcp-server] aftersales_mcp_server - [traceId=trc-d13-e0f3dda7ae] MCP <- Java GET /api/tickets/by-request/req-7d8a4335f889 httpStatus=200 status=ok
2026-12-18 12:28:35.254 INFO  [agent] agents.aftersales_agent.aftersales_agent - [traceId=trc-d13-e0f3dda7ae] recover_submit: FOUND existing ticketId=TKT-20261218-4348A742 for requestId=req-7d8a4335f889, skipping retry
2026-12-18 12:28:37.135 INFO  [java] [traceId=trc-d13-e0f3dda7ae] [http-nio-127.0.0.1-8081-exec-10] i.g.a.service.service.TicketService - Finished post-commit response delay 2500ms ticketId=TKT-20261218-4348A742 requestId=req-7d8a4335f889
```

> 关键观察：`exec-10` 在 `.633` 完成事务提交并进入 `2500ms` 睡眠；`.206` MCP Server 触发 `0.6s` 超时；Agent 仅用 `11ms` 切换到 `recover_submit` 发起反查；`exec-1` 仅耗时 `15ms` 即命中已提交工单并返回；直到 1.88 秒后的 `12:28:37.135`，`exec-10` 才结束延迟。全程零重复 `POST`、零重复扣减。

---

## 三、并发测试 A：同一 `request_id` 幂等与冲突（并发 10 × 3 轮）

- **A1（同键同内容）**：10 个线程携带相同 `request_id` 申请退 `ITEM-001-A` 1 件（¥60）。
- **A2（同键异内容）**：10 个线程携带相同 `request_id`，其中 5 个申请变体 A（退 1 件 `WRONG_ITEM`，¥60），5 个申请变体 B（退 2 件 `DISLIKED`，¥120）。

| 轮次 | 场景 | 并发数 | 墙钟耗时 | HTTP 响应分布 | 胜出变体 | MySQL 工单数 | 订单预占（分） | 结果 |
| :---: | :--- | :---: | :---: | :--- | :---: | :---: | :---: | :---: |
| 1 | A1 同键同内容 | 10 | 810 ms | `201: 1`, `200: 9` | — | 1 | 6000 | PASS |
| 1 | A2 同键异内容 | 10 | 213 ms | `200/201: 5`, `409: 5` | B | 1 | 12000 | PASS |
| 2 | A1 同键同内容 | 10 | 132 ms | `201: 1`, `200: 9` | — | 1 | 6000 | PASS |
| 2 | A2 同键异内容 | 10 | 120 ms | `200/201: 5`, `409: 5` | B | 1 | 12000 | PASS |
| 3 | A1 同键同内容 | 10 | 114 ms | `201: 1`, `200: 9` | — | 1 | 6000 | PASS |
| 3 | A2 同键异内容 | 10 | 125 ms | `200/201: 5`, `409: 5` | A | 1 | 6000 | PASS |

---

## 四、并发测试 B：不同 `request_id` 竞争同一订单额度（并发 10 × 3 轮）

目标：`ORD-20261201-001` 的 `ITEM-001-A`（共 2 件可退，单价 ¥60），10 个线程各自携带不同 `request_id`，每人申请退 1 件。

| 轮次 | 并发数 | 墙钟耗时 | `201 Created` | `409 INSUFFICIENT_REFUND_QUOTA` | MySQL 工单数 | 明细预占件数 | 订单预占（分） | 结果 |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| 1 | 10 | 203 ms | 2 | 8 | 2 | 2 | 12000 | PASS |
| 2 | 10 | 172 ms | 2 | 8 | 2 | 2 | 12000 | PASS |
| 3 | 10 | 129 ms | 2 | 8 | 2 | 2 | 12000 | PASS |

---

## 五、结论

1. **超时恢复**：在真实 MySQL 8 环境下，Java 先提交再延迟响应，MCP Server 超时后 Agent 携带同一 `trace_id` 与原 `request_id` 反查命中，数据库严格只有 **1 张工单、1 次额度预占**。
2. **幂等与防冲突**：同一 `request_id` 并发重复提交时，同内容严格 1 次创建 + N-1 次幂等重放；异内容严格只有先抢到锁的变体胜出，其余全部返回 `409 IDEMPOTENCY_CONFLICT`。
3. **防超退**：不同 `request_id` 并发竞争同一订单/商品额度时，依赖 `SELECT ... FOR UPDATE` 订单级排他行锁串行化校验与预占，累计预占严格等于可用额度（2 件 / ¥120），无任何超退。
