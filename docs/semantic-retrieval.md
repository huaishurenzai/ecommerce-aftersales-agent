# 售后知识库与语义检索

## 知识来源

[结构化条款](../agent-service-toolkit/src/agents/aftersales_agent/policy_clauses.json)含 8 条交易规则和 150 条常见问答。[模拟商城售后操作手册](../agent-service-toolkit/src/agents/aftersales_agent/service_manual.md)含 8 章 48 节，覆盖拆包、入库、优惠、支付、换修、大件、价保与自提。手册只提供操作指引。实际退款期限、金额、订单资格和审核条件由 Java 服务提供。

新增手册内容时，用二级标题标记章节编号和名称，用三级标题标记小节编号和主题，正文应能独立回答一个问题。保留已发布的编号。程序按小节切分，生成 faq-章节号-小节号和出处，检查重复编号和空正文。修改后重启 Python 服务，各进程在首次语义查询时重新构建内存索引。

## 本地运行

在项目根目录执行以下命令。先按项目说明安装 Python 主环境，重新执行 uv sync 后需要重新安装语义检索依赖。

```powershell
$py = "agent-service-toolkit/.venv/Scripts/python.exe"
uv pip install --python $py -r agent-service-toolkit/requirements-semantic.txt
& $py scripts/prepare_policy_models.py
& $py scripts/prepare_policy_models.py --check
& $py evals/semantic_benchmark.py
& $py evals/manual_validation.py
```

下载脚本固定 Xenova 发布的 [BGE-small-zh-v1.5](https://huggingface.co/Xenova/bge-small-zh-v1.5) 和 [BGE-reranker-base](https://huggingface.co/Xenova/bge-reranker-base) 的版本及 SHA-256。可通过参数 `--endpoint https://hf-mirror.com` 下载同一版本。权重存储在项目的 .local/rag，Compose 将该目录只读挂载为 /models/rag。本机可用 POLICY_MODEL_DIR 指定目录，推理使用 ONNX Runtime CPU。

## 检索和回答

POLICY_RETRIEVAL 默认值为 auto。下表说明各模式在[检索评测](../evals/semantic_benchmark.py)中的含义。

|模式|处理方式|
|---|---|
|bm25|中文相邻字符对的 BM25 评分|
|policy|查询扩展、BM25、标题加权|
|dense|使用 BGE 生成归一化的 512 维 CLS 向量，FAISS IndexFlatIP 精确查找内积最高的条款|
|fusion|将 policy 和 dense 各自前 15 条按 RRF 融合，常数为 10|
|rerank|使用 BGE 交叉编码器对融合结果前 6 条重新排序|
|auto|优先保留明确的标题和词法匹配，使用语义查找补充候选，排序存在歧义时才调用重排模型|

auto 在模型文件缺失或语义推理失败时使用 policy。没有明确词法匹配时，最高向量分低于 0.48 则不返回候选。最高分达到 0.65 或前两名相差至少 0.025 时直接采用向量排序，其他情况使用重排模型。参数针对模拟语料设置，分数不表示回答正确的概率。

常见问答直接引用原文。手册问题命中明确标题或特定条件时直接引用该节。其余手册问题由模型从候选编号中选取引用，程序验证编号并从原文组织回答。模型可以返回空集合，非法编号会被拒绝。金额、时限等动态字段由规则接口填充。离线模式直接使用检索条款。
