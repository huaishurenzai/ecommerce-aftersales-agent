"""Evaluate human-written queries on the local policy corpus."""
from pathlib import Path
from time import perf_counter
from statistics import mean
import importlib.util

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("policy", ROOT/"agent-service-toolkit/src/agents/aftersales_agent/policy_rag.py")
rag = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rag)
QUERIES = {
    "签收多久还能申请售后": "window", "自动审核的金额门槛": "amount",
    "退货后预占额度怎么释放": "release", "哪些订单状态可以申请": "status",
    "七天无理由可以先打开箱子吗": "faq-01-01", "试穿了衣服吊牌还在": "faq-01-02",
    "冷链包裹冰袋不凉了": "faq-02-01", "买的水果都烂了": "faq-02-02",
    "海鲜死了怎么拍": "faq-02-03", "定制刻字刻错了": "faq-03-01",
    "定制款怎么量尺寸": "faq-03-02", "美妆色号不对": "faq-04-02",
    "粉饼摔碎要怎么拍照": "faq-04-04", "兑换码报错": "faq-05-01",
    "充值充了两次": "faq-05-02", "运费险怎么赔付": "faq-06-01",
    "运费险拒赔后能申诉吗": "faq-06-05", "自寄运费险需要什么凭证": "faq-06-04",
    "没录开箱视频商品破损怎么办": "faq-07-08", "快递外箱被压扁": "faq-07-03",
    "商家虚假发货没揽收": "faq-08-03", "预售发货推迟": "faq-08-02",
    "怎么请平台介入": "faq-09-01", "仲裁结果如何申请复核": "faq-09-06",
    "金卡会员有专属客服吗": "faq-10-03", "寄回时地址怎么看": "faq-11-01",
    "退货快递单号填错": "faq-11-04", "换货想换尺码": "faq-12-01",
    "发票抬头开错": "faq-13-02", "维修报价包括哪些费用": "faq-14-05",
    "家电维修进度如何查": "faq-14-03", "游客买的东西怎么查订单": "faq-15-02",
    "生鲜水果腐烂还缺斤少两重量不足": "faq-02-02 faq-02-04",
    "虚拟商品充值重复而且填错了账号": "faq-05-02 faq-05-03",
    "发票抬头和税号都要改": "faq-13-02 faq-13-03",
    "运费险保单在哪查，赔付标准是什么": "faq-06-01 faq-06-02"
}


def test_retrieval():
    assert rag.DOCS
    for text in ("忘了录开箱视频", "没拍拆箱录像，还能补什么", "没有开箱视频"):
        hits = rag.candidates(text)
        assert rag.faq_selection(text, hits) == ["faq-07-08"]
    assert rag.candidates("商品破损时开箱录像怎么拍")[0] == "faq-07-01"
    assert all(set(ids.split()) <= rag.DOCS.keys() for ids in QUERIES.values())
    assert "faq-06-01" in rag.retrieve("运费险赔付标准")


if __name__ == "__main__":
    test_retrieval()
    lines = ["# 售后政策检索评测", "",
             f"{len(rag.DOCS)} 条切片，{len(QUERIES)} 个手工标注问题，含多条款问题。每个问题重复检索五次，排除索引构建时间。policy 使用 BM25、问法扩展和条款标题加权。对照组向量采用 96 维 LSA 嵌入和余弦相似度，RRF 合并两路各前 30 条，平滑常数为 10。", "",
             "|检索方式|Recall@3|HitRate@3|平均毫秒|","|---|---:|---:|---:|"]
    for mode in ["policy","bm25","vector","rrf"]:
        rag.retrieve("预热", mode=mode)
        recalls, times = [], []
        for q, ids in QUERIES.items():
            gold = set(ids.split())
            for _ in range(5):
                start = perf_counter()
                actual = rag.retrieve(q,mode=mode)
                times.append((perf_counter()-start)*1000)
            recalls.append(len(gold.intersection(actual))/len(gold))
        lines.append(f"|{mode}|{mean(recalls):.2%}|{mean(x>0 for x in recalls):.2%}|{mean(times):.3f}|")
    (ROOT/"docs/benchmark_rag.md").write_text("\n".join(lines)+"\n",encoding="utf8")
