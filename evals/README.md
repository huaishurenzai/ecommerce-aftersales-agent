# 电商售后 Agent 回归与评测套件（`evals/`）

## 目录结构

- `sandbox_backend.py`：每个用例独立的有状态内存沙箱后端（复刻 Java 账本、审核规则、幂等与故障注入，记录完整 `tool_trace`）。
- `runner.py`：软断言回归测试运行器，支持确定性模式与真实 LLM 模式，输出 Markdown / JSON 报告。
- `cases/day14_core.json`：第 14 天 7 条核心回归用例（`split=core`）。
- `cases/day15_dev.json`：第 15 天 16 条开发/回归用例（`split=dev`）。
- `cases/day15_holdout.json`：第 15 天 5 条预留最终验证用例（`split=holdout`），**日常调优仅跑 `dev`，避免过拟合**。
- `test_runner_failure_reporting.py`：运行器自检（验证多处失败定位与用例间数据隔离）。

## 1. 运行固定对话/工具响应的确定性回归（秒级、可重复）

```powershell
# 仅跑 dev（16 条）
.\agent-service-toolkit\.venv\Scripts\python.exe -W ignore::FutureWarning evals/runner.py `
  --cases evals/cases/day15_dev.json `
  --out-md docs/day15-dev-report.md

# 仅跑预留 holdout（5 条，用于最终验证）
.\agent-service-toolkit\.venv\Scripts\python.exe -W ignore::FutureWarning evals/runner.py `
  --cases evals/cases/day15_holdout.json `
  --split holdout

# 按分类或单条过滤
.\agent-service-toolkit\.venv\Scripts\python.exe -W ignore::FutureWarning evals/runner.py `
  --cases evals/cases/day15_dev.json --category timeout_retry
```

## 2. 单独执行真实模型验证（`--use-llm`）

先启动本机 `llama.cpp`（或其他 OpenAI 兼容模型服务）：

```powershell
& .\.local\llama\llama-server.exe --model .local/qwen-modelscope.gguf --alias qwen2.5-0.5b-instruct --host 127.0.0.1 --port 8090 --ctx-size 2048 -n 128 --parallel 1
```

再单独运行带 `--use-llm` 的代表案例（并导出含完整工具调用轨迹的 JSON 供排查）：

```powershell
$env:COMPATIBLE_MODEL = 'qwen2.5-0.5b-instruct'
$env:COMPATIBLE_API_KEY = 'local'
$env:COMPATIBLE_BASE_URL = 'http://127.0.0.1:8090/v1'

.\agent-service-toolkit\.venv\Scripts\python.exe -W ignore::FutureWarning evals/runner.py `
  --cases evals/cases/day15_dev.json `
  --case-id D02_normal_multi_turn_collect `
  --use-llm `
  --out-json .local/llm-eval-trace.json `
  --out-md .local/llm-eval-report.md
```
