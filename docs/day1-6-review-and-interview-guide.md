# 第 1~6 天阶段复盘：底层原理深挖与面试专业话术手册

> 覆盖范围：Day 1（双端工程搭建）~ Day 6（人工审核、显式状态机与模拟退款）。  
> 核心定位：**电商售后部分退款后端交易系统（资金账本 + 幂等防重 + 并发锁控 + 状态机）**。

---

## 一、前 6 天工程全景图

| 阶段 | 完成的核心能力 | 对应的核心代码 |
| :--- | :--- | :--- |
| Day 1 | 跑通 Agent 脚手架（FastAPI + Streamlit）与 Spring Boot 3 + MyBatis-Plus + MySQL 8 | [AftersalesServiceApplication.java](file:///d:/learning-record/task-antigravity/aftersales-service/src/main/java/io/github/aftersales/service/AftersalesServiceApplication.java) |
| Day 2 | 定义部分退款业务规则、两级额度账本、4 状态机、统一错误码与 REST API 契约 | [day2-domain-spec.md](file:///d:/learning-record/task-antigravity/docs/day2-domain-spec.md) |
| Day 3 | 建表（`orders` / `order_items` / `aftersales_tickets`），实现订单/历史退款/规则查询与 `X-Trace-Id` 透传 | [schema.sql](file:///d:/learning-record/task-antigravity/aftersales-service/src/main/resources/local/schema.sql)、[OrderQueryService.java](file:///d:/learning-record/task-antigravity/aftersales-service/src/main/java/io/github/aftersales/service/service/OrderQueryService.java) |
| Day 4 | 实现创建工单、后端权威算价、自动通过/人工审核判定、单事务原子预占额度与回滚 | [TicketService.java](file:///d:/learning-record/task-antigravity/aftersales-service/src/main/java/io/github/aftersales/service/service/TicketService.java) |
| Day 5 | 实现 `request_id` 唯一索引 + SHA-256 `request_hash` 指纹幂等、按 `order_id` 行锁防并发超退 | [OrderMapper.java](file:///d:/learning-record/task-antigravity/aftersales-service/src/main/java/io/github/aftersales/service/mapper/OrderMapper.java)、[TicketIdempotencyAndConcurrencyTests.java](file:///d:/learning-record/task-antigravity/aftersales-service/src/test/java/io/github/aftersales/service/TicketIdempotencyAndConcurrencyTests.java) |
| Day 6 | 实现 `EnumMap` 表驱动状态机、人工审核（拒绝释放额度）、模拟退款（预占转已退）与并发防重 | [TicketStatus.java](file:///d:/learning-record/task-antigravity/aftersales-service/src/main/java/io/github/aftersales/service/domain/enums/TicketStatus.java)、[TicketReviewAndRefundTests.java](file:///d:/learning-record/task-antigravity/aftersales-service/src/test/java/io/github/aftersales/service/TicketReviewAndRefundTests.java) |

---

## 二、6 大底层硬核重点（面试深挖必考）

### 重点 1：资金建模（整数“分” + 后端权威算价 + 两级额度账本）

1. **为什么金额统一用 `BIGINT` / `long` 存“分”，而不是 `double` / `float`？**
   - **底层原因**：`float`/`double` 遵循 IEEE 754 二进制浮点标准，很多十进制小数（如 `0.1`、`0.2`）无法精确表示，会出现 `0.1 + 0.2 = 0.30000000000000004` 的精度丢失，金融/电商账务严禁使用浮点型。
   - **为什么用 `long`（分）而不是全部用 `BigDecimal`？** 售后金额都是精确到分的整数，`long` 直接走 CPU 原生整型指令，运算快、占内存小（8 字节）、序列化为 JSON 数字无格式歧义，且避免 `BigDecimal` 忘记传 `RoundingMode` 或用 `equals` 比较标度（`1.0` vs `1.00`）的坑。
2. **后端权威算价（防客户端/LLM 篡改）**
   - 调用方（包括后续的 LLM Agent）**只传 `orderItemId` 和 `quantity`，不传金额**。由 Java 后端根据数据库实付单价计算金额，并在退完最后剩余件数时用剩余金额兜底处理分摊尾差。
3. **两级额度账本与强不变量（Invariant）**
   - 订单表 `orders`（总账）和明细表 `order_items`（明细账）同时维护 `paid`、`reserved`、`refunded` 三列，任意时刻必须守住：
     - `refunded + reserved <= paid`
     - `available = paid - refunded - reserved`
   - **为什么要有 `reserved`（预占/冻结）中间态？** 防止工单待审核或待打款期间，用户继续发起重复申请造成**超退**。
     - 建单：`available -> reserved`
     - 审核通过：状态 `PENDING_REVIEW -> APPROVED`，`reserved` 不变
     - 审核拒绝：状态 `PENDING_REVIEW -> REJECTED`，释放预占（`reserved -> available`）
     - 退款完成：状态 `APPROVED -> REFUNDED`，预占转实退（`reserved -> refunded`，`available` 不变）
   - 并在释放/结转时加入 `nextReserved < 0` 防御断言，宁可事务回滚也不允许账本穿仓成负数。

---

### 重点 2：MySQL InnoDB 锁机制、MVCC 与防死锁（核心八股！）

1. **`SELECT * FROM orders WHERE order_id = #{orderId} FOR UPDATE` 底层到底锁了什么？**
   - **锁的是索引记录，不是整张表**。因为 `order_id` 是 `orders` 表的主键（聚簇索引），InnoDB 会在聚簇索引上对匹配到的**那一条记录加行级排他锁（Record Lock / X 锁）**。
   - 效果：**同一订单的并发写操作串行排队，不同订单之间完全并发、互不阻塞**。
   - **高频追问：什么情况下 `FOR UPDATE` 会退化成“锁表”？**
     - 当 `WHERE` 条件没有命中索引（或索引失效，如对索引列做函数运算、隐式类型转换）时，InnoDB 只能全表扫描，并在 RR 隔离级别下对扫描过的每一条记录及间隙加上 Next-Key Lock，效果等同于锁全表！
2. **InnoDB RR（Repeatable Read）隔离级别下的快照读 vs 当前读**
   - **为什么必须先 `FOR UPDATE`，再查幂等记录 / 再重查工单状态？**
   - **底层机制**：InnoDB 默认隔离级别是可重复读（RR），普通 `SELECT` 属于**快照读（MVCC）**，它会在事务中**第一次执行普通 `SELECT` 时生成一个 ReadView**，之后整个事务里的普通 `SELECT` 都复用这个旧快照。
   - 如果先做了普通 `SELECT`（或拿事务外查到的旧状态），再执行 `FOR UPDATE`：即使等前一个事务提交了新工单或把状态改成了 `REJECTED`，当前事务的快照读依然看不到刚提交的数据，就会导致**重复建单、重复释放额度或重复退款**！
   - **正确做法**：事务开始先执行 `orders ... FOR UPDATE`（当前读，不提前生成旧 ReadView），拿到锁后再查询 `aftersales_tickets`，此时读到的一定是前一个事务已经提交的最新数据。
3. **死锁（Deadlock）与聚合根统一锁序**
   - **死锁 4 个必要条件**：互斥、占有且等待、不可剥夺、**循环等待**。
   - 如果 `createTicket` 是「先锁 `orders` → 再写 `aftersales_tickets`」，而 `reviewTicket` 反过来「先锁 `aftersales_tickets` → 再改 `orders`」，当两类请求并发操作同一订单时就会形成循环等待死锁。
   - **根治方案**：把 `orders` 作为领域**聚合根**，所有涉及该订单额度变更的写操作（建单、审核拒绝、模拟退款）**统一先锁 `orders` 对应行**，彻底破坏循环等待条件。

---

### 重点 3：幂等性双保险与请求指纹（`request_id` + `request_hash`）

1. **为什么必须“应用层查重 + 数据库唯一索引”双保险？**
   - 订单行锁只能串行化**同一个 `order_id`** 的请求。如果同一个 `request_id` 并发打到**两个不同订单**（`ORD-001` 和 `ORD-002`），两笔请求各自锁自己的订单行，互不阻塞，会同时绕过应用层的 `findTicketByRequestId`！
   - 此时必须靠 `aftersales_tickets` 表上的 `UNIQUE KEY uk_tickets_request_id (request_id)` 做最终物理兜底，数据库拦截第二笔并抛出 `DuplicateKeyException`。
2. **为什么必须在事务外捕获 `DuplicateKeyException`？**
   - 触发唯一键冲突时，前面已经执行过的 `order_items` / `orders` 预占额度更新必须**彻底回滚**。
   - 把 `try-catch (DuplicateKeyException)` 写在 `transactionTemplate.execute(...)` 外层，能确保内层事务先完整回滚（绝不泄漏预占额度），外层再重查已落库工单，判断是返回幂等重放（200）还是冲突（409）。
3. **为什么必须校验 `request_hash`（SHA-256 指纹）？**
   - 只按 `request_id` 查重会有一个隐蔽 Bug：调用方复用同一个 `request_id` 但改了核心参数（如数量从 1 改成 2，或换了订单），若直接返回旧单会造成语义错乱。
   - 我们对核心账务入参 `(userId, orderId, orderItemId, quantity, reasonCode)` 规范化后算 SHA-256（不含非账务文案 `reasonDetail`）：
     - `request_id` 相同 + `request_hash` 相同 → 合法超时重试 → `200 OK`（`idempotentReplay: true`）
     - `request_id` 相同 + `request_hash` 不同 → 非法篡改/复用冲突 → `409 Conflict`（`IDEMPOTENCY_CONFLICT`）

---

### 重点 4：Spring 事务底层机制（`TransactionTemplate` vs `@Transactional`）

1. **`@Transactional` 底层原理与 5 大经典失效场景**
   - 底层基于 **Spring AOP 动态代理**（有接口默认 JDK 动态代理，无接口或 Spring Boot 默认 CGLIB 子类代理），在目标方法前后织入事务开启、提交、回滚逻辑。
   - **5 大失效场景**：
     1. 方法不是 `public`；
     2. 同类内部自调用 `this.method()`（绕过了 Spring 代理对象，AOP 拦截不到）；
     3. 异常在方法内部被 `try-catch` 吞掉未重新抛出；
     4. 抛出受检异常（Checked Exception）但未指定 `rollbackFor = Exception.class`（默认仅对 `RuntimeException` 和 `Error` 回滚）；
     5. 数据库存储引擎不支持事务（如 MyISAM）。
2. **为什么我们在核心交易代码里选用 `TransactionTemplate`（编程式事务）？**
   - **精准缩小事务粒度**：把参数校验、SHA-256 计算、首次工单存在性检查放在事务外，只在“加锁 + 改账本 + 写工单”的最短路径内开启事务，减少数据库连接池占用与行锁持有时间。
   - **规避代理坑**：不存在同类自调用失效问题，且方便在事务外精准捕获 `DuplicateKeyException` 做幂等补偿。

---

### 重点 5：表驱动状态机与 `EnumMap` 底层原理

1. **状态机四要素**
   - `State`（状态：`TicketStatus`）+ `Event/Action`（动作：`TicketAction`）+ `Transition`（转移规则：`EnumMap` 转移表）+ `Side Effect`（副作用：在 `TicketService` 事务内执行额度释放/结转）。
2. **`EnumMap` 底层为什么比 `HashMap` 快且省内存？**
   - `HashMap` 需要计算 `hashCode()`、取模定位桶、处理哈希冲突（链表/红黑树）、维护 `Node` 对象及动态扩容。
   - `EnumMap` 底层就是一个定长数组 `Object[] vals`（长度等于枚举常量个数），直接用 `key.ordinal()` 作为数组下标读写，**严格 $O(1)$、零哈希冲突、无扩容开销**。
3. **为什么不引入 Spring StateMachine？**
   - 4 个状态、3 个动作属于轻量确定性状态机，「枚举 + `EnumMap` 表驱动」零依赖、易单测、一眼看清全貌，且非法转换可直接返回 `409 Conflict` + `currentStatus` + `allowedActions`；未来状态超过十几个、需要复杂前置守卫和异步事件回调时，再演进为状态模式或 Cola-StateMachine。

---

### 重点 6：线上真实支付退款演进（长事务与分布式一致性）

- **严禁把外部 HTTP 支付调用放进数据库事务**：
  1. **长事务打满连接池**：外部接口耗时长（几百 ms ~ 数秒），长时间持有 DB 连接和 `orders` 行锁，高并发下直接拖垮数据库。
  2. **分布式一致性资损风险**：支付渠道已成功打款，若本地 DB 提交失败回滚，账本仍为未退款，重试将导致重复退款。
- **工业界标准改法（引入中间态 `REFUNDING`，拆成两段短事务）**：
  1. **短事务 1**：锁订单 → 校验 `APPROVED` → 推进至 `REFUNDING` → 立刻提交释放连接和锁；
  2. **事务外**：携带幂等退款单号调用微信/支付宝退款接口；
  3. **短事务 2（回调 + 定时任务兜底查单）**：确认渠道退款成功后，锁订单 → `REFUNDING -> REFUNDED` 并完成 `reserved -> refunded` 两级账本结转。

---

## 三、可直接背诵的面试专业话术

### 1. 30 秒项目介绍（Java 售后交易核心部分）

> “在这个电商售后工单系统中，Java 后端负责最核心的资金账本、并发防超退与工单状态流转。我设计了订单级和明细级两级整数分账本，通过 `available / reserved / refunded` 三态模型守住资金不变量；在提交工单时，结合数据库 `request_id` 唯一索引、SHA-256 请求指纹和基于聚合根 `order_id` 的 `FOR UPDATE` 行锁，解决了重复提交、同 ID 篡改和并发抢额度超退问题；在审批与退款环节，采用枚举加 `EnumMap` 的表驱动状态机统一收口状态转移，并保持与建单一致的订单锁顺序彻底消除死锁。”

### 2. 连环追问标准应答模板

#### 追问链 A：高并发与幂等防重
- **问：你怎么保证同一笔请求不会重复建单、也不会并发超退？**
  - **答**：“分两层保障。**第一层是幂等防重**：采用应用层查重加数据库 `request_id` 唯一索引双保险，同时对核心账务字段算 SHA-256 存入 `request_hash`；同 ID 同指纹返回 200 幂等重放，同 ID 异指纹返回 409 冲突。如果极端并发下跨订单同 ID 绕过了单行锁，唯一索引触发 `DuplicateKeyException`，内层 `TransactionTemplate` 自动回滚预占额度，外层捕获后再查库返回准确结果。**第二层是并发防超退**：事务开始时直接对 `orders` 主键执行 `SELECT ... FOR UPDATE`，利用 InnoDB 聚簇索引行锁把同一订单的写操作串行化，不同订单之间仍完全并发。”
- **问：为什么要先加 `FOR UPDATE` 锁，再查幂等记录？**
  - **答**：“因为在 InnoDB 默认的 RR（可重复读）隔离级别下，普通 `SELECT` 是 MVCC 快照读，首次查询就会生成 ReadView。如果先查再加锁，拿到锁时依然读的是旧快照，看不到前一个事务刚提交的工单；先 `FOR UPDATE` 排队，拿到锁后再查，才能看到最新已提交数据。”

#### 追问链 B：审批并发、死锁与真实退款扩展
- **问：审核和退款为什么要锁 `orders` 表而不锁 `aftersales_tickets` 表？**
  - **答**：“为了统一加锁顺序防死锁。建单是先锁 `orders` 再写 `aftersales_tickets`，如果审核反过来先锁工单再改订单释放额度，并发下会形成循环等待死锁。统一以 `orders` 为聚合根先加行锁，并在锁内重查工单最新状态，既消灭死锁，也防止并发重复审核导致两次释放额度。”
- **问：如果要对接真实的微信/支付宝退款，现在的事务怎么改？**
  - **答**：“绝对不能把外部 HTTP 放进数据库事务，否则既会因长事务占满数据库连接池，又会因为外部已打款但本地事务回滚导致资损。改造方案是增加 `REFUNDING` 中间态，拆成两段短事务：第一段短事务把工单置为 `REFUNDING` 后立刻提交放锁；事务外带幂等单号调支付渠道；最后由异步回调加定时查单驱动第二段短事务，完成 `REFUNDING -> REFUNDED` 和 `reserved -> refunded` 的账本结转。”

#### 追问链 C：状态机与编程式事务
- **问：状态机和事务选型为什么这么做？**
  - **答**：“状态机只有 4 个状态、3 个动作，用枚举加 `EnumMap` 做表驱动状态机，底层是数组按 `ordinal()` 寻址，$O(1)$ 且零框架负担，非法流转统一抛 409 并返回 `allowedActions`。事务方面用 `TransactionTemplate` 替代 `@Transactional`，一方面可以把校验和哈希计算放在事务外缩小锁粒度，另一方面彻底规避 AOP 代理自调用失效和事务内吞异常不回滚的隐患。”

---

## 四、面试“口误红黑榜”（千万别踩这些坑）

| ❌ 容易扣分的口语说法 | ✅ 专业高分说法 |
| :--- | :--- |
| “我给 `orders` 表加了锁，只能一个线程访问这张表” | “我对 `orders` 表主键 `order_id` 加了 **InnoDB 行级排他锁（Record Lock）**，同一订单串行化，不同订单完全并发” |
| “我用了一个 Map 实现状态机” | “我用 **Java 枚举 + `EnumMap`** 实现了**表驱动状态机**，`EnumMap` 底层是数组按 `ordinal()` 寻址” |
| “把 HTTP 放事务里会导致数据库崩溃” | “会导致**长事务长时间占用数据库连接池和行锁**拖垮库，且存在外部已打款、本地回滚的**分布式一致性资损风险**” |
| “`request_hash` 里放了价格/金额” | “前端和 Agent 不传金额，金额由 Java 后端权威计算；`request_hash` 由 `userId / orderId / orderItemId / quantity / reasonCode` 算 SHA-256” |
| “拿到锁后再查一次是怕网络延迟” | “防止拿到锁外过期状态（或 InnoDB RR 旧快照读），保证读取前一个事务已提交的最新状态，命中状态机返回 409” |
