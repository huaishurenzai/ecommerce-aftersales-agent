# 电商售后工单 Agent

买家可以用中文查询售后规则和可退额度，在对话中修改退款申请，核对金额后授权提交，再按订单查询进度。项目使用模拟订单和本地记账，不调用支付渠道。

[本机启动](#本机启动) · [服务部署](docs/refund-ha.md) · [测试说明](evals/README.md) · [对话回归评测](agent-harness/README.md)

## 离线评测报告

| 评测集 | 对照策略通过率 | 加固策略通过率 | 交互式报告 |
| --- | ---: | ---: | --- |
| 扩充集 | 133/200（66.5%） | **183/200（91.5%）** | [在线查看 200 条用例](https://htmlpreview.github.io/?https://raw.githubusercontent.com/huaishurenzai/ecommerce-aftersales-agent/main/docs/evaluation/benchmark-200.html) · [HTML 文件](docs/evaluation/benchmark-200.html) |
| 核心集 | 41/60（68.3%） | **57/60（95.0%）** | [在线查看 60 条用例](https://htmlpreview.github.io/?https://raw.githubusercontent.com/huaishurenzai/ecommerce-aftersales-agent/main/docs/evaluation/benchmark-60.html) · [HTML 文件](docs/evaluation/benchmark-60.html) |

两组评测使用模拟订单，扩充集包含核心场景。打开报告后，可按策略、类别和通过状态筛选，点击用例查看对话、工具调用和检查结果。下载 HTML 文件后也可离线查看。

## 试办一笔部分退款

使用新初始化的模拟账号 `U-1001`。这笔订单含 2 件杯刷，每件 15 元。

| 操作 | 页面结果 |
| --- | --- |
| 登录后，在订单 `ORD-20261201-001` 下点击**申请退款** | 助手列出订单中的商品和可退件数 |
| 输入「杯刷退1件，寄错了」 | 退款明细显示 1 件，预计退款 15 元 |
| 输入「改成两件」 | 明细更新为 2 件、30 元，同时显示修改前的数量和金额 |
| 核对明细，输入买家交易密钥，点击**确认提交退款申请** | 生成一张 30 元的工单，并显示提交时的审核状态 |
| 点击**查询最新进度** | 助手返回工单号与当前状态，模拟记账完成后显示已退款 |

只想查看报价时，在授权前点击**取消申请**即可。提交成功会使用这笔订单的可退额度。需要人工审核的场景可用「ORD-20261203-003 无线降噪耳机退1件，破损了」查看提示。

## 本机启动

准备 Docker Engine 或 Docker Desktop、Docker Compose v2 和 Python 3。以下命令均从仓库根目录执行。

### 1. 配置账号与模型

```sh
python scripts/setup_demo.py
```

脚本根据 [`.env.example`](.env.example) 创建 `.env`，为 MySQL、RabbitMQ 和模拟买家生成独立的随机凭据。已有 `.env` 时会保留原文件。手动配置和多账号示例见[退款授权说明](docs/refund-review.md)。

| 配置项 | 用途 |
| --- | --- |
| `REFUND_ACCOUNTS` | 登录和查询。输入 JSON 中 `U-1001` 对应的值 |
| `REFUND_APPROVAL_USERS` | 确认提交。输入 `U-1001:` 后的交易密钥 |
| `REFUND_APPROVAL_OPERATORS` | 人工审核与异常处理。按需配置，限操作员使用 |
| `COMPATIBLE_BASE_URL`、`COMPATIBLE_MODEL`、`COMPATIBLE_API_KEY` | 服务端调用兼容 OpenAI 的模型接口。按模型服务提供的地址、模型名和密钥填写 |

模板默认连接宿主机的 `http://host.docker.internal:8090/v1`。使用本地模型时需先启动模型服务，并确认容器能访问该地址。使用远程模型时请替换上表中的三项模型配置。Compose 不包含模型权重。[语义检索](docs/semantic-retrieval.md)可选，未安装检索模型时使用关键词检索。

### 2. 启动服务

```sh
docker compose config --quiet
docker compose up -d --build
docker compose ps
```

新建 MySQL 数据卷时自动执行[建表和模拟数据脚本](scripts/init-db/)。使用已有数据库时，请先阅读[数据库迁移说明](docs/refund-ha.md)。

打开[售后服务中心](http://127.0.0.1:8501/)，使用账号访问密钥登录。若服务仍在启动，可用 `docker compose logs --tail 80 aftersales-service refund-api streamlit-app` 查看日志。执行 `docker compose down` 停止服务并保留数据卷。

## 工作原理

```mermaid
flowchart LR
    U[买家] --> W[Streamlit]
    W -->|登录、对话与确认| F[FastAPI / LangGraph]
    W -->|买家交易授权| J[Spring Boot]
    F -->|MCP 工具| J
    F -->|会话检查点| R[(Redis)]
    J -->|核对申请| R
    J -->|订单、工单与退款任务| D[(MySQL)]
    J -->|投递任务| Q[RabbitMQ]
    Q -->|消费消息| J
```

- [售后 Agent](agent-service-toolkit/src/agents/aftersales_agent/) 处理多轮对话、商品澄清、订单查询和政策检索。申请变动后重新报价。
- [退款接口](agent-service-toolkit/src/refund_api.py) 按登录账号和会话保存申请。买家在网页上单独授权，聊天内容无法直接触发提交。
- [Java 服务](aftersales-service/src/main/java/io/github/aftersales/service/service/) 计算金额、检查订单归属和剩余额度，在事务内核销授权、创建工单并预占额度。提交结果未知时，客户端先按原请求编号查询。
- 审核通过后，后台将预占金额转为已退金额。工单状态和退款任务共同防止重复记账。

## 测试与技术文档

- **Java**　在 `aftersales-service` 目录用 JDK 17 执行 `./mvnw test`，Windows 使用 `.\mvnw.cmd test`。
- **Python**　按[评测说明](evals/README.md)运行离线对话测试、网页测试和服务集成测试。
- **回归评测**　[Agent Harness](agent-harness/README.md) 使用固定的模拟订单，比较两种策略在规则咨询、多轮退款、订单切换、超时恢复和越权请求上的表现。
- **设计说明**　[Agent 工作流](docs/agent-execution.md) · [授权与确认](docs/refund-review.md) · [并发控制](docs/refund-concurrency.md) · [异步记账](docs/refund-streams.md) · [退款诊断](docs/refund-diagnosis.md)

Python 售后服务基于 [agent-service-toolkit](https://github.com/JoshuaC215/agent-service-toolkit/tree/ab558df54842099b36347c15c630c16ffa96cb15)，保留其 [MIT 许可证](agent-service-toolkit/LICENSE)。
