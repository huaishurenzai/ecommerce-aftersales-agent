# 售后服务的 Python 组件

[项目启动与演示](../README.md) · [接口与授权](../docs/refund-review.md) · [测试](../evals/README.md)

| 入口 | 用途 |
| --- | --- |
| [streamlit_app.py](src/streamlit_app.py) | 买家登录、订单选择、退款对话、申请核对与进度查询 |
| [refund_portal.py](src/refund_portal.py) | 向退款 API 发送账号访问密钥，向 Java 授权接口发送交易密钥 |
| [run_refund_api.py](src/run_refund_api.py) | 启动 FastAPI 退款接口，使用 Redis 保存会话 |
| [aftersales_agent](src/agents/aftersales_agent/) | 处理多轮对话、政策检索和退款申请 |
| [mcp_server](src/mcp_server/) | 提供订单、规则和工单工具，调用 Java 服务 |

在本目录使用 Python 3.12 和 uv 执行 `uv sync --frozen` 安装依赖。可选的检索依赖见[语义检索](../docs/semantic-retrieval.md)。

通用服务入口为 `src/run_service.py`，通用示例界面为 `src/toolkit_demo.py`。售后网站使用仓库根目录的 [Compose 配置](../docker-compose.yml)。

通用服务基于 [Joshua Carroll 的 agent-service-toolkit](https://github.com/JoshuaC215/agent-service-toolkit/tree/ab558df54842099b36347c15c630c16ffa96cb15)。原项目使用 [MIT 许可证](LICENSE)。
