"""Separate paraphrases for checking the configured policy retriever."""
from benchmark_rag import rag, ROOT

QUESTIONS = {
    "同个单子的两件衣服为什么显示一个快递号": "16-06",
    "只想拒收其中一箱，另外一箱已经收了，怎么办理": "16-05",
    "我想看看退回商品的检测照片，怎么申诉": "17-05",
    "仓库点数比我寄出去的少，要拿什么材料核实": "17-03",
    "买了一套特惠组合，只退掉里面的一件要注意什么": "18-04",
    "剩下的东西达不到送礼门槛了，礼物也要寄回吗": "18-05",
    "同一订单退了好几次，怎样把每笔钱和售后单配起来": "19-06",
    "在哪里能找到支付机构的退款交易号": "19-04",
    "送去检修以后我搬家了，修好能寄到新家吗": "20-04",
    "设备已经换新，查保修要准备哪几个单据": "20-05",
    "家具原来的木头保护架丢了，寄回时能让物流帮忙加固吗": "21-03",
    "交旧家电时要向回收员索要什么单据": "21-05",
    "申请价格保护被拒，怎么再核实一次": "22-05",
    "申请补差时，对比的手机容量不同可以吗": "22-03",
    "店员已经收了退货，网上的状态还是没变": "23-04",
    "件放进快递柜关门了，系统没显示已寄出": "23-06",
}

if __name__ == "__main__":
    assert rag.semantic_index().index.ntotal == len(rag.DOCS)
    lines = ["# 新手册改写问题检索验证", "", "检索策略确定后编写的模拟问句，直接运行检索函数。", "",
             "|方法|首条命中|前三条命中|", "|---|---:|---:|"]
    for mode in ("policy", "dense", "auto"):
        hits = [(f"faq-{gold}", rag.retrieve(q, mode=mode)) for q, gold in QUESTIONS.items()]
        assert all(key in rag.DOCS for key, _ in hits)
        lines.append(f"|{mode}|{sum(key in ids[:1] for key,ids in hits)}/{len(hits)}|{sum(key in ids for key,ids in hits)}/{len(hits)}|")
    lines += ["", "|问句|目标条款|auto 前三条|","|---|---|---|"]
    for q, (key, ids) in zip(QUESTIONS, hits):
        lines.append(f"|{q}|{key}|{', '.join(ids)}|")
    (ROOT / "docs/manual-validation.md").write_text("\n".join(lines)+"\n", encoding="utf8")
