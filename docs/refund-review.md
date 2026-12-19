# 退款申请的版本核对与提交授权

## 两个页面同时操作一笔退款

用户在页面 A 申请退一件杯刷，预计退款 15 元。在页面 B 改成两件后，页面 A 仍显示 15 元。仅使用请求号防重可以阻止同一申请重复入账，却无法证明用户看到过新的 30 元申请。

[独立退款入口](../agent-service-toolkit/src/refund_api.py) 将操作分为发送消息和确认申请。服务端根据 Bearer 密钥确定业务用户，以用户和会话 UUID 共同定位 SQLite 检查点。普通消息只允许使用查询工具。用户需要在核对页看到商品、件数、原因和预计金额后，对相应版本单独确认。客户端应展示完整核对页，不能收到凭据就自动提交。

| 步骤 | 用户操作 | 接口响应 | 数据库结果 |
| --- | --- | --- | --- |
| 1 | 申请退一件 | 返回核对页 A，1,500 分 | 未建单 |
| 2 | 改成两件 | 返回核对页 B，列出件数和金额变更 | 未建单 |
| 3 | 确认 A | HTTP 409 | 未建单 |
| 4 | 确认 B | HTTP 200，状态 submitted | 新增一张 3,000 分工单 |
| 5 | 再次确认 B | HTTP 409 | 仍为一张工单 |

**三种编号的作用**

- `review_id` 由服务端随机生成，绑定当前账号、会话和最新检查点，5 分钟内有效。新一轮对话、成功消费凭据或重启服务都会使旧凭据失效。重新发送“继续申请”可重新核对未提交草稿。
- `request_id` 用于 Java 工单幂等和超时反查。出现提交结果未知时保留原请求号，新的核对页标明 `action=recover`。用户确认恢复后先反查，明确未建单才允许按原请求号重试。
- `X-Trace-Id` 标识一次 HTTP 请求，传入这次请求触发的 MCP 和 Java 调用。返回 409 时先检查事件中的 `decision`，区分会话忙、过期版本和通过文本直接确认。

## 部署与调用

使用已有的 JDK 17、MySQL 和 Agent Python 环境。按仓库 README 启动 Java 服务。以下命令在仓库根目录运行，使用独立的 SQLite 文件。示例生成临时演示密钥，实际使用应从受控配置注入每个账号独立的随机密钥。

```powershell
$python = ".\agent-service-toolkit\.venv\Scripts\python.exe"
$key = & $python -c "import secrets; print(secrets.token_urlsafe(32))"
$env:REFUND_ACCOUNTS = @{"U-1001"=$key} | ConvertTo-Json -Compress
$env:SQLITE_DB_PATH = Join-Path $PWD ".local/refund-api.sqlite"
$env:AFTERSALES_JAVA_BASE_URL = "http://127.0.0.1:8081"
& $python agent-service-toolkit/src/run_refund_api.py
```

[启动程序](../agent-service-toolkit/src/run_refund_api.py) 默认监听 127.0.0.1:8091。启动时完成 MCP 握手、检查六个必要工具和初始化 SQLite。GET /ready 返回 204 表示进程已完成初始化，不代表 Java 或模型提供商始终可用。

| 请求 | 输入 | 行为 |
| --- | --- | --- |
| POST /sessions/{UUID}/messages | `{"text":"ORD-20261201-001 杯刷退一件，寄错了"}` | 按需返回 review，金额单位为分 |
| POST /sessions/{UUID}/messages | `{"text":"改成两件"}` | 返回新的 review 和 changes |
| POST /sessions/{UUID}/confirm | `{"review_id":"核对页返回的32位十六进制值"}` | 仅在用户明确确认时调用 |

两个 POST 接口均需 Authorization 请求头，值为 Bearer、空格与账号密钥。凭据错误返回 401，额外传入用户身份、后端地址或交易参数返回 422。客户端应在 409 后重新取得核对页，不能用新凭据静默重试。授权控制覆盖独立入口。原通用聊天服务和 Java 直连接口应留在可信网络内，避免绕过独立入口。

## 实测与复现

```powershell
& $python evals/test_refund_api.py
Set-Location aftersales-service
.\mvnw.cmd package
Set-Location ..
& $python scripts/refund_stream_test.py --review-only
& $python scripts/refund_trace.py .local/stream-review.log
```

联调脚本依赖与[异步退款实验](refund-streams.md)相同的本机 MySQL 和 Python 库。此模式无需启动 Redis。使用自动分配的本机端口和临时数据库，仅针对模拟订单验证确认和建单，不执行真实支付。

- [隔离测试](../evals/test_refund_api.py) 使用进程内 HTTP、真实 SQLite 和模拟工具，共执行 44 个 HTTP 请求。覆盖身份冒用、跨账号复用确认、金额变化、过期、重启、跨订单查询和提交后超时。模拟一次写入正在等待时，另外 20 次并发确认全部返回 409。另直接检查工具权限，拒绝未授权建单、跨用户读取、未授权反查和未知工具。
- [联调测试](../scripts/refund_stream_test.py) 启动 Uvicorn、stdio MCP、Spring Boot 和 MySQL，使用规则可识别的表达完成上表流程。核验数据库件数对应的退款金额、工单数量及 Java 日志中的追踪编号。日志中两次旧版本或重复提交均未调用工具，仅一次建单成功。
- [追踪汇总](../scripts/refund_trace.py) 按 HTTP 状态、授权决策、工具结果和耗时汇总。新增 refund_event 事件不记录用户原话、账号、订单号、访问密钥或确认凭据。SQLite 中仍保存原始对话，其他组件的运行日志也可能含业务标识，需限制读取权限并设置保留期限。

## 面试中如何说明设计边界

“如果旧页面点确认时，服务端直接拿最新草稿提交，即使只创建一张工单，金额也可能与用户看到的不一致。我把确认凭据绑定到页面对应的会话版本，工具执行前再次核对申请字段，Java 最后在事务里检查可退额度。测试时我同时检查 HTTP 响应、实际工具调用和数据库结果。”

当前服务使用单进程内的会话互斥和一次性凭据。重启后恢复草稿需要重新确认。多实例部署前需迁移到共享检查点与授权存储，将版本校验和一次性消费改成原子操作。当前金额由订单明细单价和件数计算，若未来支持动态运费、优惠重算，还需让 Java 在建单事务中校验已确认的报价版本。
