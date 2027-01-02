# 售后对话回归评测

评测程序使用固定的模拟订单，记录每轮回复、工具调用、状态变化和新增工单。默认比较两种处理策略。两者使用相同的初始订单和故障设置。

- `v1_baseline` 在提交超时后按请求编号查询结果。
- `v2_hardened` 在确认没有工单后复用原请求编号进行有限次重试，并检查工具调用权限和用户输入。

[核心集](datasets/benchmark_v1.jsonl)有 60 条用例。[扩充集](datasets/benchmark_v2.jsonl)有 200 条，包含核心场景。两份数据分别统计，覆盖规则咨询、多轮申请、跨订单状态、故障处理和越权请求。详见[标注与评分说明](datasets/ANNOTATION_SPEC.md)。

## 交互式报告

- [查看扩充集报告（200 条）](https://htmlpreview.github.io/?https://raw.githubusercontent.com/huaishurenzai/ecommerce-aftersales-agent/main/docs/evaluation/benchmark-200.html) · [HTML 文件](../docs/evaluation/benchmark-200.html)
- [查看核心集报告（60 条）](https://htmlpreview.github.io/?https://raw.githubusercontent.com/huaishurenzai/ecommerce-aftersales-agent/main/docs/evaluation/benchmark-60.html) · [HTML 文件](../docs/evaluation/benchmark-60.html)

搜索 `L4_D16`，点击用例展开明细。切换策略，可以查看提交超时且未查到工单时，两种策略各自执行了哪些操作。

## 运行测试

在仓库根目录使用 Python 3.12、uv 和 PowerShell 执行以下命令。默认使用关键词检索，无需外部模型或数据库。

```powershell
uv sync --project agent-service-toolkit --locked
$py = ".\agent-service-toolkit\.venv\Scripts\python.exe"
$env:USE_FAKE_MODEL = "true"
$env:POLICY_RETRIEVAL = "policy"
$env:LANGSMITH_TRACING = "false"
$env:PYTHONPATH = "agent-harness\src;evals;agent-service-toolkit\src"
& $py -m pytest -q agent-harness/tests
& $py -m agent_harness.runner
& $py -m agent_harness.dashboard
```

默认读取扩充集。打开 `agent-harness/reports/dashboard.html` 查看每条对话和工具调用。程序同时生成 `comparison_data.json` 和 `comparison_report.md`。测试通过率按用例统计，部分故障用例要求停止提交并保留申请。

运行核心集时可单独指定目录。

```powershell
& $py -m agent_harness.runner --dataset agent-harness/datasets/benchmark_v1.jsonl --out-dir agent-harness/reports/core60
& $py -m agent_harness.dashboard --input agent-harness/reports/core60/comparison_data.json --output agent-harness/reports/core60/dashboard.html
```

修改[用例生成脚本](datasets/build_benchmark.py)后，执行 `& $py agent-harness/datasets/build_benchmark.py` 重新生成两份数据。Java、MySQL、Redis 和 RabbitMQ 的测试方法见[服务集成测试](../evals/README.md#服务集成测试)。

## 可选的模型评分

在运行器中添加 `--judge` 会将咨询问题、回答和参考数据发送到配置的模型服务。兼容接口需要 `COMPATIBLE_BASE_URL` 和 `COMPATIBLE_API_KEY`，也可单独配置 `ZHIPUAI_API_KEY`。模型评分单独展示，不改变程序检查结果。

在 Windows 上使用 [Qwen2.5-3B-Instruct](https://modelscope.cn/models/Qwen/Qwen2.5-3B-Instruct-GGUF) 复评时，先运行默认扩充集，再将模型保存在 `.local/qwen2.5-3b-instruct-q4_k_m.gguf`，将 llama.cpp 的服务程序放在 `.local/llama/llama-server.exe`。脚本校验模型文件后，在本机临时启动服务。

```powershell
& $py agent-harness/review_qwen.py
& $py agent-harness/review_qwen.py --facts
```

第一条命令评阅咨询回复和 [6 组成对回答](datasets/qwen_judge_controls.json)，结果写入 `reports/qwen_3b_review.json`。第二条命令根据用例标注的必答要点复评咨询回复，结果写入 `reports/qwen_3b_facts.json`。两个路径均相对于 `agent-harness` 目录。
