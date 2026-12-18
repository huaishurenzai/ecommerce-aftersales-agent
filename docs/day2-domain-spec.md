# 第 2 天设计文档：部分退款规则、工单状态机与 REST API 契约

本文档作为后续第 3 天至第 20 天（MySQL 建表、Spring Boot 业务实现、MCP Server 封装、LangGraph 状态机与回归测试）的**统一设计基准**。

---

## 1. 核心设计原则与口径

1. **金额统一使用整数“分”（`*_cents`）**：避免浮点数精度误差，例如 `6000` 表示 ¥60.00。
2. **金额由 Java 后端权威计算**：Agent、MCP 与调用方**只传商品明细 ID 和退款数量**，不传退款金额；后端根据订单明细实付单价计算本次申请金额。
3. **两级额度账本（订单级 + 明细级）**：
   - 明细级（`order_items`）：
     - `quantity`：购买数量
     - `refunded_quantity`：已退款数量
     - `reserved_quantity`：预占中数量（对应状态为 `PENDING_REVIEW` 或 `APPROVED` 的工单）
     - `available_quantity = quantity - refunded_quantity - reserved_quantity`
   - 订单级（`orders`）：
     - `paid_amount_cents`：订单实付总额
     - `refunded_amount_cents`：已退款总额
     - `reserved_amount_cents`：预占总额
     - `available_amount_cents = paid_amount_cents - refunded_amount_cents - reserved_amount_cents`
   - **强不变量（Invariant）**：
     - 任意时刻：`refunded_quantity + reserved_quantity <= quantity`
     - 任意时刻：`refunded_amount_cents + reserved_amount_cents <= paid_amount_cents`
4. **单事务原子性**：创建工单时，校验额度、预占额度、写入工单在同一个数据库事务内完成；任意一步失败全部回滚。

---

## 2. 部分退款业务规则

### 2.1 准入校验规则（不满足直接拒绝，不建工单）

| 序号 | 校验项 | 规则说明 | 失败 HTTP 状态 | 业务错误码 |
| :--- | :--- | :--- | :---: | :--- |
| 1 | 订单存在性 | `orderId` 必须存在 | 404 | `ORDER_NOT_FOUND` |
| 2 | 订单归属校验 | `order.userId == request.userId` | 403 | `ORDER_OWNERSHIP_MISMATCH` |
| 3 | 订单状态门槛 | 仅 `DELIVERED`（已签收）或 `COMPLETED`（已完成）允许售后 | 409 | `ORDER_STATUS_NOT_ELIGIBLE` |
| 4 | 售后时效门槛 | 距离签收时间 `<= 15` 天 | 409 | `AFTERSALES_WINDOW_EXPIRED` |
| 5 | 商品明细归属 | `orderItemId` 必须属于该 `orderId` | 400 | `ORDER_ITEM_NOT_FOUND` |
| 6 | 数量合法性 | `quantity >= 1` 且 `quantity <= item.available_quantity` | 409 | `INSUFFICIENT_REFUND_QUOTA` |
| 7 | 金额额度校验 | `computedAmountCents <= order.available_amount_cents` | 409 | `INSUFFICIENT_REFUND_QUOTA` |

### 2.2 退款金额计算规则

- 常规情况：`apply_amount_cents = item.unit_price_cents * apply_quantity`
- 若明细存在分摊尾差且本次为退完最后剩余件数：`apply_amount_cents = item.paid_amount_cents - item.refunded_amount_cents - item.reserved_amount_cents`
- 本项目模拟数据保证 `paid_amount_cents == unit_price_cents * quantity`，便于心算与回归断言核对。

### 2.3 自动通过 vs 人工审核判定规则

满足以下**任意一条**，工单初始状态为 `PENDING_REVIEW`（待人工审核），否则自动通过，初始状态为 `APPROVED`（已通过待退款）：

| 规则编号 | 触发条件 | 阈值 / 取值 | 说明 |
| :--- | :--- | :--- | :--- |
| `R1_HIGH_AMOUNT` | 单笔申请金额超过自动审批上限 | `apply_amount_cents > 10000`（¥100.00） | 高金额退款需人工复核 |
| `R2_SENSITIVE_REASON` | 申请原因需要核验凭证或定责 | `reasonCode` 为 `DAMAGED`（商品破损）或 `QUALITY_ISSUE`（质量/过期问题） | 需人工核对照片/物流凭证 |
| `R3_EXTENDED_WINDOW` | 超过 7 天无理由期（第 8~15 天） | `daysSinceDelivered > 7` 且 `<= 15` | 超出 7 天但仍在 15 天售后窗内 |

> 常规原因枚举（`reasonCode`）：
> - `WRONG_ITEM`：寄错商品（常规）
> - `MISSING_ITEM`：漏发/少件（常规）
> - `DISLIKED`：不想要/拍错（常规）
> - `DAMAGED`：商品破损（触发人工审核）
> - `QUALITY_ISSUE`：质量问题（触发人工审核）

### 2.4 幂等与并发控制规则

1. **幂等键**：`request_id` 为必填字段，数据库建立唯一索引。
2. **请求指纹**：后端对 `(userId, orderId, orderItemId, quantity, reasonCode)` 规范化后计算 SHA-256 存入 `request_hash`。
3. **重复请求处理**：
   - `request_id` 已存在且 `request_hash` **相同** → 返回已有工单（HTTP 200，`idempotentReplay: true`），**不重复扣减额度**。
   - `request_id` 已存在但 `request_hash` **不同** → 返回 HTTP 409 `IDEMPOTENCY_CONFLICT`。
4. **并发防超退**：创建工单事务开始时执行 `SELECT ... FROM orders WHERE order_id = ? FOR UPDATE`，对同一订单的并发申请加行级排他锁，确保累计预占永不超过可退总额。

---

## 3. 工单状态机与额度变化

### 3.1 状态枚举

| 状态枚举值 | 中文含义 | 是否终态 | 额度含义 |
| :--- | :--- | :---: | :--- |
| `PENDING_REVIEW` | 待人工审核 | 否 | 金额与数量处于**预占（reserved）**状态 |
| `APPROVED` | 已通过待退款 | 否 | 金额与数量处于**预占（reserved）**状态 |
| `REJECTED` | 已拒绝 | 是 | **释放预占**，退回可用额度（available） |
| `REFUNDED` | 已退款 | 是 | **预占转为已退**（reserved → refunded） |

### 3.2 状态流转图

```mermaid
stateDiagram-v2
    [*] --> PENDING_REVIEW: 创建工单（触发 R1/R2/R3 审核规则）\n预占额度 reserved += amt, available -= amt
    [*] --> APPROVED: 创建工单（满足自动通过条件）\n预占额度 reserved += amt, available -= amt
    PENDING_REVIEW --> APPROVED: 人工审核通过\n额度保持 reserved 不变
    PENDING_REVIEW --> REJECTED: 人工审核拒绝\n释放额度 reserved -= amt, available += amt
    APPROVED --> REFUNDED: 模拟退款完成\n预占转已退 reserved -= amt, refunded += amt
    REJECTED --> [*]
    REFUNDED --> [*]
```

### 3.3 非法状态转换处理

所有未在状态流转图中定义的转换均返回 HTTP `409 Conflict`，错误码为 `INVALID_TICKET_STATUS_TRANSITION`，并在响应体中返回 `currentStatus` 和允许的下一步动作：
- 对 `APPROVED`、`REJECTED`、`REFUNDED` 再次调用审核接口 → 409 拒绝（不重复改状态，不重复释放额度）。
- 对 `PENDING_REVIEW`、`REJECTED`、`REFUNDED` 调用模拟退款接口 → 409 拒绝。

---

## 4. REST API 接口契约

- **服务地址**：`http://127.0.0.1:8081`
- **链路追踪**：所有请求支持并透传请求头 `X-Trace-Id`（若未传，后端自动生成 UUID 并在响应头及日志中回显）。
- **统一错误响应体**：

```json
{
  "errorCode": "INSUFFICIENT_REFUND_QUOTA",
  "message": "商品 SKU-TEE-01 剩余可退数量为 1，无法申请退 2 件",
  "traceId": "trc-20261209-001",
  "details": {
    "orderId": "ORD-20261202-002",
    "orderItemId": "ITEM-002-A",
    "requestedQuantity": 2,
    "availableQuantity": 1,
    "availableAmountCents": 9000
  }
}
```

### 4.1 订单与规则查询接口（Day 3）

#### 1) 查询用户订单列表
- `GET /api/orders?userId={userId}`
- 用途：当用户只说“我那单寄错了一件”未提供订单号时，Agent 拉取该用户最近订单辅助定位。
- 响应 `200 OK`：返回订单摘要列表（含 `orderId`、`status`、`deliveredAt`、`paidAmountCents`、`availableAmountCents` 及商品名称摘要）。

#### 2) 查询订单详情与实时可退额度
- `GET /api/orders/{orderId}?userId={userId}`
- 用途：核对订单归属、签收时间、每个商品明细的数量与剩余可退额度。
- 响应 `200 OK`：

```json
{
  "orderId": "ORD-20261201-001",
  "userId": "U-1001",
  "status": "DELIVERED",
  "deliveredAt": "2026-12-06T14:00:00+08:00",
  "paidAmountCents": 21500,
  "refundedAmountCents": 0,
  "reservedAmountCents": 0,
  "availableAmountCents": 21500,
  "items": [
    {
      "orderItemId": "ITEM-001-A",
      "skuId": "SKU-CUP-01",
      "productName": "保温杯（白色 500ml）",
      "unitPriceCents": 6000,
      "quantity": 2,
      "refundedQuantity": 0,
      "reservedQuantity": 0,
      "availableQuantity": 2,
      "paidAmountCents": 12000,
      "availableAmountCents": 12000
    }
  ]
}
```

#### 3) 查询订单历史退款/工单记录
- `GET /api/orders/{orderId}/refund-history?userId={userId}`
- 用途：核对历史已退/预占/被拒工单记录。
- 响应 `200 OK`：

```json
{
  "orderId": "ORD-20261202-002",
  "tickets": [
    {
      "ticketId": "TKT-20261205-0001",
      "requestId": "req-hist-0001",
      "orderItemId": "ITEM-002-A",
      "productName": "纯棉 T 恤（L 码）",
      "quantity": 1,
      "refundAmountCents": 9000,
      "reasonCode": "DISLIKED",
      "status": "REFUNDED",
      "createdAt": "2026-12-05T10:30:00+08:00"
    }
  ]
}
```

#### 4) 查询部分退款规则
- `GET /api/rules/partial-refund`
- 用途：让 Agent 动态读取退款政策，避免把阈值硬编码在 Prompt 里。
- 响应 `200 OK`：

```json
{
  "aftersalesWindowDays": 15,
  "autoApproveMaxAmountCents": 10000,
  "autoApproveMaxDaysSinceDelivered": 7,
  "manualReviewReasonCodes": ["DAMAGED", "QUALITY_ISSUE"],
  "eligibleOrderStatuses": ["DELIVERED", "COMPLETED"]
}
```

### 4.2 工单创建与反查接口（Day 4 & Day 5 & Day 11）

#### 5) 创建部分退款工单
- `POST /api/tickets`
- Headers：`Content-Type: application/json`，`X-Trace-Id: <trace_id>`
- 请求体：

```json
{
  "requestId": "req-20261209-1001",
  "userId": "U-1001",
  "orderId": "ORD-20261201-001",
  "orderItemId": "ITEM-001-A",
  "quantity": 1,
  "reasonCode": "WRONG_ITEM",
  "reasonDetail": "收到颜色不对，寄错了一件白色保温杯"
}
```

- 响应：
  - 首次创建成功：`201 Created`（`idempotentReplay: false`）
  - 幂等重放成功：`200 OK`（`idempotentReplay: true`）
  - 响应体示例：

```json
{
  "ticketId": "TKT-20261209-0001",
  "requestId": "req-20261209-1001",
  "orderId": "ORD-20261201-001",
  "orderItemId": "ITEM-001-A",
  "quantity": 1,
  "refundAmountCents": 6000,
  "status": "APPROVED",
  "reviewRequired": false,
  "reviewReason": null,
  "idempotentReplay": false,
  "orderQuotaSnapshot": {
    "paidAmountCents": 21500,
    "refundedAmountCents": 0,
    "reservedAmountCents": 6000,
    "availableAmountCents": 15500
  },
  "traceId": "trc-20261209-001",
  "createdAt": "2026-12-09T16:10:00+08:00"
}
```

#### 6) 按 `request_id` 反查工单（超时恢复核心接口）
- `GET /api/tickets/by-request/{requestId}`
- 响应：
  - 查到：`200 OK`，返回工单完整信息（同上）。
  - 未查到：`404 Not Found`，`errorCode: "TICKET_NOT_FOUND"`。

#### 7) 按 `ticket_id` 查询工单
- `GET /api/tickets/{ticketId}`
- 响应：`200 OK` 或 `404 Not Found`。

### 4.3 人工审核与模拟退款接口（Day 6）

#### 8) 人工审核
- `POST /api/tickets/{ticketId}/review`
- 请求体：

```json
{
  "decision": "APPROVE",
  "reviewer": "admin-01",
  "comment": "核验破损照片属实，同意部分退款"
}
```
> `decision` 枚举：`APPROVE`（通过，流转至 `APPROVED`） / `REJECT`（拒绝，流转至 `REJECTED` 并释放预占额度）。

- 响应：`200 OK` 返回更新后的工单与最新 `orderQuotaSnapshot`；非法状态或重复审核返回 `409 Conflict` (`INVALID_TICKET_STATUS_TRANSITION`)。

#### 9) 模拟退款完成
- `POST /api/tickets/{ticketId}/simulate-refund`
- 前置条件：仅 `APPROVED` 状态允许执行。
- 效果：状态流转至 `REFUNDED`，订单与明细的 `reserved` 扣减、`refunded` 增加、`available` 不变。
- 响应：`200 OK` 返回更新后的工单与最新 `orderQuotaSnapshot`；非 `APPROVED` 状态返回 `409 Conflict`。
