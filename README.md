# 电商售后工单 Agent

面向部分退款场景的**有状态交易型 Agent** 实战项目。将「对话编排与超时恢复」放在 Python（LangGraph + FastMCP），将「金额权威计算、状态机、事务、幂等与并发锁」下沉到 Java（Spring Boot 3 + MyBatis-Plus + MySQL 8）。

## 架构与模块边界

```text
Streamlit UI (8501) ──HTTP──▶ FastAPI Agent Service (8080)
                                   │ LangGraph StateGraph + SQLite Checkpointer
                                   ▼ MCP stdio (常驻长会话复用, stderr 日志隔离)
                              FastMCP Server (aftersales_mcp_server.py)
                                   │ HTTP + X-Trace-Id + 读超时
                                   ▼
                              Java Spring Boot 3 (8081)
                                   │ TransactionTemplate + FOR UPDATE + UNIQUE(request_id)
                                   ▼
                              MySQL 8 (3307)
```

- **复用的开源脚手架**：`agent-service-toolkit/` 中的 FastAPI HTTP/SSE 服务壳子、Streamlit 聊天界面、SQLite Checkpointer 挂载、模型路由与基础 Dockerfiles（源自 [agent-service-toolkit](https://github.com/JoshuaC215/agent-service-toolkit/tree/ab558df54842099b36347c15c630c16ffa96cb15)）。
- **完全自研的核心模块**：
  - `aftersales-service/`：订单/规则/历史退款查询、部分退款权威金额计算（含尾差兜底）、两级额度预占与事务回滚、`request_id` 唯一约束 + SHA-256 哈希冲突校验、订单级 `SELECT ... FOR UPDATE` 排他行锁、显式枚举审批状态机、MDC `X-Trace-Id` 过滤与事务提交后延迟故障注入。
  - `agent-service-toolkit/src/mcp_server/`：FastMCP 工具服务端与常驻 stdio 长会话客户端、统一错误信封与 `classify_tool_outcome()`。
  - `agent-service-toolkit/src/agents/aftersales_agent/`：LangGraph 多轮状态机（槽位抽取 + LLM 原文对齐 Grounding 护栏、商品歧义追问、确认门禁与 `request_id` 持久化、超时优先反查与有限同键重试）。
  - `scripts/`：数据库初始化脚本、真实三端超时恢复演示脚本与两组可独立重跑的并发测试脚本。
  - `evals/`：单用例独立沙箱后端、软断言回归测试运行器、21 条中文评测用例（16 `dev` + 5 `holdout`）与 5 条真实模型代表案例。

---

## 方式 A：Docker Compose 一键启动（推荐交付环境）

> 前置条件：已安装 Docker Desktop / Docker Engine 与 Docker Compose v2。

1. 复制环境变量模板并修改密码与模型地址：
   ```powershell
   Copy-Item .env.example .env
   ```
2. 启动 MySQL 8、Java 服务、FastAPI Agent 服务与 Streamlit 界面（首次启动会自动执行 `scripts/init-db/01-schema.sql` 与 `02-seed-data.sql`）：
   ```powershell
   docker compose up -d --build
   ```
3. 查看健康状态与日志：
   ```powershell
   docker compose ps
   docker compose logs -f aftersales-service agent-service
   ```
4. 浏览器打开 [Aftersales Agent](http://127.0.0.1:8501/?agent=aftersales-agent) 开始体验。
5. 停止并清理数据卷（如需重置为全新数据库）：
   ```powershell
   docker compose down -v
   ```

---

## 方式 B：本机原生启动（Windows PowerShell）

> 前置条件：JDK 17（已设置 `JAVA_HOME`）、MySQL 8（`mysqld` / `mysql` 在 PATH）、Python 3.12 与 `uv`。

### 1. 启动 MySQL 8（端口 3307）
```powershell
$mysqlData = (Resolve-Path .local/mysql).Path
mysqld --no-defaults --console --bind-address=127.0.0.1 --port=3307 --mysqlx=OFF "--datadir=$mysqlData"
```

### 2. 初始化全新/干净数据库
```powershell
# 创建或重建 aftersales 库并导入建表与相对时间模拟数据（也可改为 -Database aftersales_clean）
.\scripts\init_clean_db.ps1 -Database aftersales -Recreate
```

### 3. 启动 Java 售后交易服务（端口 8081）
```powershell
$env:SPRING_PROFILES_ACTIVE = 'local'
$env:AFTERSALES_DB_PASSWORD = (Get-Content .local/mysql-password.txt -Raw).Trim()
$env:AFTERSALES_DB_URL = 'jdbc:mysql://127.0.0.1:3307/aftersales?useUnicode=true&characterEncoding=utf8&serverTimezone=Asia/Shanghai'

# 方式 3a：直接通过 Maven 启动
Set-Location aftersales-service
.\mvnw.cmd spring-boot:run

# 方式 3b：打包后启动（如需触发本地超时演示，把 SPRING_PROFILES_ACTIVE 改为 'local,demo' 并设置延迟）
# $env:SPRING_PROFILES_ACTIVE = 'local,demo'
# $env:AFTERSALES_DEMO_POST_COMMIT_DELAY_MS = '2500'
# & "$env:JAVA_HOME\bin\java.exe" "-Dfile.encoding=UTF-8" -jar target/aftersales-service-0.0.1-SNAPSHOT.jar
```
健康检查：`GET http://127.0.0.1:8081/api/demo-records/1` 应返回 `{"id":1,"message":"MySQL connection verified"}`。

### 4. 启动本地模型服务（可选，若使用 `llama.cpp`）
```powershell
& .\.local\llama\llama-server.exe --model .local/qwen-modelscope.gguf --alias qwen2.5-0.5b-instruct --host 127.0.0.1 --port 8090 --ctx-size 2048 -n 128 --parallel 1
```

### 5. 启动 FastAPI Agent 服务（端口 8080）
```powershell
Set-Location agent-service-toolkit
$env:HOST = '127.0.0.1'
$env:PORT = '8080'
$env:AFTERSALES_JAVA_BASE_URL = 'http://127.0.0.1:8081'
$env:COMPATIBLE_MODEL = 'qwen2.5-0.5b-instruct'
$env:COMPATIBLE_API_KEY = 'local'
$env:COMPATIBLE_BASE_URL = 'http://127.0.0.1:8090/v1'
$env:SQLITE_DB_PATH = '../.local/agent.sqlite'
.\.venv\Scripts\python.exe src/run_service.py
```

### 6. 启动 Streamlit 界面（端口 8501）
```powershell
Set-Location agent-service-toolkit
$env:AGENT_URL = 'http://127.0.0.1:8080'
.\.venv\Scripts\python.exe -m streamlit run src/streamlit_app.py --server.address 127.0.0.1 --server.port 8501
```

---

## 干净环境验收：正常退款申请与数据库核对

1. 打开 [http://127.0.0.1:8501/?agent=aftersales-agent](http://127.0.0.1:8501/?agent=aftersales-agent)。
2. 输入：`订单 ORD-20261201-001 的杯刷退 1 件，寄错了` → 确认界面展示商品、数量 1 件、预计退款 ¥15.00 与幂等请求号。
3. 输入：`确认` → 界面提示提交成功，核定退款金额 **¥15.00**，状态 **APPROVED**。
4. 在 MySQL 中核对落库结果：
   ```sql
   SELECT ticket_id, request_id, order_item_id, quantity, refund_amount_cents, status, trace_id
     FROM aftersales_tickets
    WHERE order_id = 'ORD-20261201-001';

   SELECT order_id, paid_amount_cents, refunded_amount_cents, reserved_amount_cents
     FROM orders
    WHERE order_id = 'ORD-20261201-001';
   -- 预期：reserved_amount_cents = 1500
   ```

---

## 测试、并发与评测命令

```powershell
# Java 全量单元测试（24 条，H2 内存库）
Set-Location aftersales-service; .\mvnw.cmd test

# 第 13 天：真实三端超时恢复演示（需 Java 以 local,demo 启动，延迟 2500ms）
.\agent-service-toolkit\.venv\Scripts\python.exe scripts/day13_timeout_recovery_demo.py --rounds 2 --mcp-timeout 0.6

# 第 13 天：两组真实 MySQL 并发测试（需 Java 以 local 启动，延迟 0ms）
.\agent-service-toolkit\.venv\Scripts\python.exe scripts/day13_concurrency_same_request.py --concurrency 10 --rounds 3
.\agent-service-toolkit\.venv\Scripts\python.exe scripts/day13_concurrency_quota_race.py --concurrency 10 --rounds 3

# 第 14~17 天：确定性回归评测（16 dev + 5 holdout）
.\agent-service-toolkit\.venv\Scripts\python.exe -W ignore::FutureWarning evals/runner.py --cases evals/cases/day15_dev.json evals/cases/day15_holdout.json
```

---

## 项目文档索引

- [售后知识库检索、模型引用与评测](docs/rag-study-plan.md)
- [双实例审核、MySQL MVCC、缓存与分布式限流](docs/refund-concurrency.md)
- [退款异常诊断、热点订单并发查询与过载保护](docs/refund-diagnosis.md)

- [退款确认版本控制、独立 API 部署、调用追踪与并发验证](docs/refund-review.md)

- [GLM 直接分类与混合策略对照实验、FastAPI 和 SSE 接口验证](docs/flash-comparison.md)

- [GLM-4-Flash 实测、复合咨询与退款金额核验](docs/glm-agent-review.md)
- [长对话管理、退款原因澄清与配对评测](docs/agent-p0.md)
- [售后 Agent 自然语言评测、申请修改与历史会话恢复](docs/agent-language-context.md)
- [Redis Streams 异步模拟退款、并发测试与故障恢复](docs/refund-streams.md)（默认关闭，开启后新审核通过的工单会自动执行模拟退款）

- 20 天逐日计划与验收标准：[docs/20-day-plan.md](docs/20-day-plan.md)
- 第 13 天超时恢复与并发实测报告：[docs/day13-concurrency-and-timeout-report.md](docs/day13-concurrency-and-timeout-report.md)
- 第 16 天真实模型评测与修复复盘：[docs/day16-llm-eval-and-fix-report.md](docs/day16-llm-eval-and-fix-report.md)
- 第 17 天正式评测报告：[docs/day17-evaluation-report.md](docs/day17-evaluation-report.md)
- 评测套件使用说明：[evals/README.md](evals/README.md)
