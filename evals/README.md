# 售后工单测试

使用 Python 3.12 和 uv。在仓库根目录执行以下命令。Windows PowerShell 使用 `.venv\Scripts\python.exe`，Linux 和 macOS 使用 `.venv/bin/python`。

## 离线对话测试

```powershell
uv sync --project agent-service-toolkit --locked
$py = ".\agent-service-toolkit\.venv\Scripts\python.exe"
$env:USE_FAKE_MODEL = "true"
& $py evals/runner.py --cases evals/cases/core.json evals/cases/dev.json evals/cases/holdout.json
& $py -m pytest -q -c agent-service-toolkit/pyproject.toml agent-service-toolkit/tests/app/test_refund_portal.py evals/test_semantic_policy.py
```

每条用例使用独立的内存订单、额度和会话。测试检查工单数量、金额、审核状态、提交次数和超时后的查询结果。网页测试使用模拟接口。以上命令无需买家密钥或外部模型。

| 用例 | 内容 |
| --- | --- |
| [core.json](cases/core.json) | 工单创建、额度和超时恢复 |
| [dev.json](cases/dev.json) | 多轮对话、歧义澄清、历史退款与人工审核 |
| [holdout.json](cases/holdout.json) | 独立的预留场景 |
| [llm_representative.json](cases/llm_representative.json) | 使用模型提取口语表达中的申请字段 |

使用 `--case-id` 选择单条用例，使用 `--out-json .local/results.json` 导出报告。要测试模型，另开终端配置 `COMPATIBLE_BASE_URL`、`COMPATIBLE_MODEL`、`COMPATIBLE_API_KEY`，并在运行器命令中添加 `--use-llm --model openai-compatible`。

[对话回归评测](../agent-harness/README.md)包含 60 条核心用例和 200 条扩充用例，可分别比较超时恢复和权限检查策略。

## 服务集成测试

在安装 JDK 17、MySQL 8 和 Redis 的 Windows 主机上，将 `JAVA_HOME` 指向 JDK，确保能通过 PATH 运行 `mysqld`，将 `REDIS_SERVER` 设为 Redis 可执行文件的完整路径。使用临时数据库和本机端口。测试结束后自动关闭临时服务。

```powershell
Push-Location aftersales-service
.\mvnw.cmd package
Pop-Location
$py = ".\agent-service-toolkit\.venv\Scripts\python.exe"
uv pip install --python $py pymysql requests pika
$env:NO_PROXY = "127.0.0.1,localhost"
& $py scripts/refund_stream_test.py --pytest
```

[退款任务测试](../docs/refund-streams.md)还会启动临时 RabbitMQ。测试日志位于 `.local/`。
