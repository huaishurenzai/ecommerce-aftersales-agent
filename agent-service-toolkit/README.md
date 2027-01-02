# 售后 Agent 与退款接口

[启动说明](../README.md#本机启动)使用仓库根目录的 Docker Compose 配置同时启动网页、Python 服务和 Java 服务。所有金额以 Java 服务的计算结果为准。

| 入口 | 用途 |
| --- | --- |
| [streamlit_app.py](src/streamlit_app.py) | 买家登录、填写申请、核对金额和查询进度 |
| [run_refund_api.py](src/run_refund_api.py) | 处理买家会话、授权和退款申请 |
| [run_service.py](src/run_service.py) | 提供售后 Agent 的 HTTP 接口，默认使用 DUMMY |
| [aftersales_mcp_server.py](src/mcp_server/aftersales_mcp_server.py) | 通过 MCP 访问 Java 订单、规则与工单接口 |

[对话流程](../docs/agent-execution.md) · [语义检索](../docs/semantic-retrieval.md) · [测试说明](../evals/README.md) · [许可证](LICENSE)
