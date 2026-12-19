# 售后政策 RAG 学习计划

适合已有 Java、MySQL、Redis 和 Spring Boot 项目经验，了解 RAG 基本概念的同学。以下按已有可运行实现、每天投入 2 小时估算。目标是能解释设计、修改检索逻辑和定位错误。

## 从两个问题理解业务

用户问“签收了十天还要人工审核吗”，需要查售后期限和人工审核条件。用户问“我的钱为什么没到账”，需要查这张订单的工单状态和异步任务。前者由政策检索回答，后者由退款异常诊断回答。金额、件数和授权始终由交易服务校验。

## 按调用顺序阅读代码

1. [inquiry.py](../agent-service-toolkit/src/agents/aftersales_agent/inquiry.py) 中的 make_plan 判断是否涉及政策。execute_inquiry 调用 MCP 的 get_partial_refund_rules，从 Java 读取当前规则。泛问规则时直接给出摘要。明确询问签收天数和人工审核时同时解释申请期限和审核条件。
2. [policy_clauses.json](../agent-service-toolkit/src/agents/aftersales_agent/policy_clauses.json) 将知识分为八条，每条独立记录编号、标题、检索词、正文和来源。正文使用占位符引用当前规则。条款内容由项目维护者编写。
3. [policy_rag.py](../agent-service-toolkit/src/agents/aftersales_agent/policy_rag.py) 将相邻汉字组成词项。BM25 根据词频、文档长度和逆文档频率排序。另一种检索先对 TF-IDF 矩阵做截断奇异值分解，在六维潜在语义空间计算余弦相似度。两种排序按 RRF 融合，再根据关键词得分调整顺序。候选条款必须有词项匹配，最多保留三条。
4. answer_policy 将候选主题交给 GLM-4-Flash。首位结果与问题重合的有效词项少于两个时，向模型提供八条主题的目录。模型只选择编号，Pydantic 检查格式和类型，程序检查编号范围，从选中的原文生成答复。目录补充检索适用于当前小型知识库，扩充语料时应控制目录长度和输入成本。
5. [refund_api.py](../agent-service-toolkit/src/refund_api.py) 返回 citations，记录查询方式和条款编号。模型超时或编号越界时不引用条款。运费、发票等未覆盖的问题转人工核实。检索流程不能授权建单。

## 运行评测

在仓库根目录执行。第一条命令不访问模型，第二条会用本地配置的 glm-4-flash 处理模拟问题。第三条需要本地 Java 服务已打包，测试脚本会启动临时 MySQL、Java、MCP 和 FastAPI。

```powershell
$python = '.\agent-service-toolkit\.venv\Scripts\python.exe'
& $python evals/policy_eval.py
& $python evals/policy_eval.py --live
& $python scripts/refund_stream_test.py --review-only
```

[评测脚本](../evals/policy_eval.py) 分别记录检索候选、最终引用和完整 Agent 行为。policy-results.json 只计政策问答阶段。policy-graph.json 从用户消息进入 LangGraph 开始计时，使用模拟业务工具，不包含真实 HTTP 和数据库开销。两个文件均在 .local 目录。

## 本机评测

| 评测对象 | 问题数量 | 结果 |
| --- | ---: | --- |
| BM25 与混合检索 | 25 | 两种检索首位各命中 25 条 |
| 混合检索的口语改写 | 8 | 前三位命中 4 条 |
| 政策问答模块 | 25 | 引用集合与标注一致 25 条，P95 为 1302 ms |
| 政策问答模块的口语改写 | 8 | 引用集合与标注一致 8 条，P95 为 695 ms |
| 独立的 LangGraph 首轮测试 | 12 | 8 条有依据的问题选对 7 条，4 条未覆盖的问题全部拒答，未调用建单工具 |

前两组共 33 条问题参与开发。问答模块的上述记录中，31 条使用 GLM-4-Flash 选择主题，2 条直接读取签收时间规则。P95 采用最近秩法，包含检索、主题选择和条款渲染。统计范围仅限本地模拟问题，模型响应与网络耗时会变化。

检索阶段和问答阶段应分开评估。例如口语表达可能与原文缺少重合词项，模型可以借助条款目录定位资料。对明确询问哪些订单状态支持退款的问题，程序直接读取 Java 返回的 eligibleOrderStatuses。运行 `--graph` 可以单独复测 12 条问题。

[12 条回归测试明细](policy-graph.csv) 中，8 条问题引用了预期条款，4 条问题转人工核实。每条问题只调用一次 get_partial_refund_rules。该组问题经过调试，回归结果与首次独立测试分开记录。

## 练习安排

| 时间 | 练习内容 |
| --- | --- |
| 第 1 天 | 找出申请期限、审核时间、订单金额和退款进度的数据来源，说明各自的更新时间 |
| 第 2 天 | 改动模拟规则中的审核金额，检查回复与引用是否随之变化 |
| 第 3 至 4 天 | 手算一条查询的 BM25 和 RRF 排名，查看同义表达在语料中的词项重合情况 |
| 第 5 至 6 天 | 检查低匹配问题是否进入目录选择，构造超时、非法编号和缺少规则字段的测试 |
| 第 7 至 8 天 | 阅读两个结果文件，区分意图分类、检索、模型选择和回答生成中的错误 |
| 第 9 至 10 天 | 独立增加条款，另写一组未用于调试的问题，复测引用准确性和拒答情况 |
