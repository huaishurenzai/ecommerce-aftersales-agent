# 退款授权与申请确认

## 网页操作与账号配置

[售后服务中心](http://127.0.0.1:8501/)使用两种买家密钥。登录、查询和试填使用账号访问密钥。提交前，在退款明细中核对商品、数量、原因和金额，再输入买家交易密钥。聊天框不接收密钥。

首次运行可在项目根目录执行 `python scripts/setup_demo.py`，为 `U-1001` 创建两种密钥。以下配置允许 `U-1001` 提交申请，`U-2002` 可以查看自己的订单和试填。操作员仅在需要人工审核时配置。

```dotenv
REFUND_ACCOUNTS='{"U-1001":"<访问密钥一>","U-2002":"<访问密钥二>"}'
REFUND_APPROVAL_USERS=U-1001:<买家交易密钥>
REFUND_APPROVAL_OPERATORS=staff-01:<操作员密钥>
```

每个占位符分别用 `python -c "import secrets; print(secrets.token_urlsafe(32))"` 生成的独立值替换。密钥长度为 32 到 128 个字符，允许英文字母、数字、下划线和短横线。多个交易账号使用逗号分隔，例如 `U-1001:<交易密钥一>,U-2002:<交易密钥二>`。更新配置后执行 `docker compose up -d aftersales-service refund-api`。仅向每位访客单独发送自己需要的密钥。

## 从核对到提交

1. [网页客户端](../agent-service-toolkit/src/refund_portal.py)使用账号访问密钥调用 `GET /orders`，通过 `POST /sessions/{UUID}/messages` 与助手对话。服务端依据访问密钥确定账号，Redis 按账号和会话保存申请。
2. [退款接口](../agent-service-toolkit/src/refund_api.py)返回明细、预计金额和 `review_id`。金额以分为单位。修改数量、商品或原因后，页面显示更新后的明细。旧申请页面提交时收到 HTTP 409。
3. 买家确认后，网页服务直接向 Java 的 `POST /api/tickets/authorizations` 发送交易密钥和本次申请详情。Java 核实订单归属，签发五分钟有效的一次性凭据。
4. 网页服务向 `POST /sessions/{UUID}/confirm` 发送 `review_id` 与一次性凭据。Java 检查最新会话、商品、件数、原因和金额，在事务中核销凭据、预占额度并创建工单。事务失败时这些变更一并回滚。
5. 若提交结果未知，点击**查询原申请结果**。系统按原 `request_id` 查询工单，若需再次提交，页面会重新显示供买家核对的明细。

## 操作员权限

人工审核和异常处理使用独立的操作员密钥。模拟记账连续失败后，系统保留预占额度。操作员核实退款尚未执行后，可向 `POST /api/tickets/{ticketId}/cancel-failed` 提交取消原因。服务会核对工单与任务状态，在同一事务内释放额度并记录操作员、时间、原因、金额及件数。

Redis 包含原始对话，运行日志可能包含业务编号。应限制访问并设置保留期限。Java 接口与通用聊天服务只供受信任的内部调用。
