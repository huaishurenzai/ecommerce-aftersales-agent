"""Compare retrieval on the same in-memory corpus, without calling an LLM."""
import csv
import math
import time
from statistics import mean
from benchmark_rag import rag, ROOT, QUERIES

EXTRA = {
    "纸箱瘪了一大块怎么留凭证": "07-03",
    "拆快递的时候忘了拍视频能补交什么": "07-08",
    "买了三样，物流怎么分成好几个包裹了": "16-01",
    "箱子里只装了两件，清单明明写了三件": "16-02",
    "正装到了，送的小样还在路上吗": "16-03",
    "两样东西的退货地点不同，能装一起吗": "16-04",
    "退回去快递显示对方收了，平台还让我发货": "17-01",
    "寄回时忘记往箱子里放售后编号": "17-02",
    "退了三件仓库却只认两件": "17-03",
    "之前换过新机，验货说机器编号对不上": "17-04",
    "不认同退货验货的结论怎么办": "17-05",
    "退衣服时把自己的钥匙落在兜里了": "17-06",
    "凑满减买的东西退一件为什么少退了钱": "18-01",
    "订单取消后怎么领回用掉的券": "18-02",
    "券退回来了却已经超过使用日期": "18-03",
    "两家店合起来付款的折扣怎么分": "18-06",
    "一半余额一半银行卡支付怎么核账": "19-01",
    "原来付款的卡已经销户了怎么办": "19-02",
    "分期买的手机退了，账单怎么看": "19-05",
    "修理单一直显示在等零件": "20-01",
    "机器有时坏有时好，送去检测又正常了": "20-02",
    "送修的充电线没跟着机器回来": "20-06",
    "洗衣机退货是先找人拆还是先约快递": "21-01",
    "住六楼没电梯，大件怎么搬下去": "21-02",
    "约了上门收货，等了一天也没人来": "21-04",
    "旧手机回收被压价，怎么要求重新评估": "21-06",
    "刚买完就降价，能申请退差额吗": "22-01",
    "找不到价格保护按钮": "22-02",
    "价保差额给我退到哪里了": "22-06",
    "去实体店退东西时二维码过期了": "23-02",
    "可以让家人替我拿去门店退吗": "23-03",
    "驿站柜子太小塞不进去包裹": "23-05",
}
if __name__ == "__main__":
    index_start = time.perf_counter()
    index = rag.semantic_index()
    print(index.index.ntotal, index.index.d, flush=True)
    lines = ["# 售后知识检索对照", "",
             f"共 {len(rag.DOCS)} 条。FAISS 向量维度 {index.index.d}，模型加载与建索引用时 {time.perf_counter()-index_start:.2f} 秒。",
             "手工编写的回归问题，每种方式预热后每题运行一次，按问题平均计算 Recall@3。耗时不含对话编排与回答生成。", "",
             "|题组|方法|首条命中|Recall@3|平均毫秒|P95 毫秒|","|---|---|---:|---:|---:|---:|"]
    with (ROOT/"docs/semantic-results.csv").open("w", newline="", encoding="utf8") as f:
        writer = csv.writer(f)
        writer.writerow(["group","method","question","expected","actual","ms"])
        for name, cases in [("原有", QUERIES), ("补充", {q:"faq-"+i for q,i in EXTRA.items()})]:
            for mode in ["bm25","policy","dense","fusion","rerank","auto"]:
                rag.retrieve("查询",mode=mode)
                top, recall, elapsed = [], [], []
                for q, ids in cases.items():
                    gold = set(ids.split())
                    assert gold <= rag.DOCS.keys()
                    start = time.perf_counter()
                    hits = rag.retrieve(q,mode=mode)
                    elapsed.append((time.perf_counter()-start)*1000)
                    top.append(bool(gold.intersection(hits[:1])))
                    recall.append(len(gold.intersection(hits))/len(gold))
                    writer.writerow([name,mode,q,ids," ".join(hits),round(elapsed[-1],2)])
                lines.append(f"|{name}|{mode}|{sum(top)}/{len(top)}|{mean(recall):.1%}|{mean(elapsed):.2f}|{sorted(elapsed)[math.ceil(.95*len(top))-1]:.2f}|")
                print(lines[-1],flush=True)
    (ROOT/"docs/semantic-benchmark.md").write_text("\n".join(lines)+"\n",encoding="utf8")
