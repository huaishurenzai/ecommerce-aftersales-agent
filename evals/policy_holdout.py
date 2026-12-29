"""Fixed, single-label policy questions. Evaluate retrieval and final citations separately."""
import argparse
import asyncio
import csv
from pathlib import Path
import re
import sys
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent-service-toolkit/src/agents/aftersales_agent"))
import policy_rag as rag

QUESTIONS = {
    "window": ["售后入口会在收货后第几天关闭？", "快递放在驿站好久，退货时效怎么算？", "申请售后最迟能拖到啥时候？", "过了半个月还在退货期限里吗？", "申请退款的截止日按签收日算吗？"],
    "amount": ["单笔申请到多少块钱要人来审？", "金额高了是不是要走人工审批？", "一笔退两百元会不会需要审核？", "退款金额恰好一百也得人工看吗？", "有没有自动放行的金额门槛？"],
    "age": ["签收没满七天会因为时间被送去人工吗？", "到货一周多了还能自动审批吗？", "签收超过多少天会要求复核？", "收货十二天后申请要等客服审批吗？", "为什么晚几天提申请就得转人工？"],
    "reason": ["发来就是坏的，申请时要人审吗？", "外壳磕破了会直接通过吗？", "质量不合格的售后是不是需要复核？", "杯底漏水为什么还要人工审核？", "哪些退货原因一定要客服过目？"],
    "status": ["订单还在配送中能办售后么？", "还没点确认收货，支持申请退款吗？", "已完成的单子有退款资格吗？", "什么状态的订单开放售后入口？", "我买的东西还没发出，可以走部分退款吗？"],
    "quota": ["已退的钱算不算进剩余可退额度？", "实付九十，怎么核算还能退的钱？", "审核还没结束为什么可退余额变少？", "申请中的钱是不是先从可用数里扣掉？", "可退金额要扣除哪些部分？"],
    "release": ["被驳回后，件数多久能恢复？", "申请没通过，冻结的那部分会回来吗？", "审核拒绝之后还占着额度么？", "工单被否决了，可退数量会加回去吗？", "退款申请被拒会一直占用我的余额吗？"],
    "quantity": ["一单买了五个只想退两个行么？", "同款商品能拆成两次提交吗？", "已经退了一件，还能再退几件怎么算？", "申请件数是否要减去处理中那部分？", "一个申请能同时选两个不同商品吗？"],
    "unknown": ["退货运费险怎么报销？", "发票丢失后可以补开么？", "退款后积分扣多少？", "寄回商品需要我自付邮费吗？", "可以换成另一个颜色吗？", "退回的钱能指定银行卡吗？", "申请通过后物流上门取件吗？", "退货能开电子收据吗？", "优惠券可以重新领么？", "外包装扔了还能退款吗？", "海外订单有没有关税补偿？", "退回去寄哪个仓库？"]
}


def rank(query):
    vocab, idf, bm, basis, vectors = rag.index()
    freq = rag.terms(re.sub("退款|售后规则|售后政策", " ", query))
    q = np.array([min(freq[t], 2) for t in vocab])
    x = (np.log1p(q)*idf) @ basis
    channels = {"BM25": bm @ q, "LSA": vectors @ x / max(1e-9, np.linalg.norm(x))}
    fused = np.zeros(len(rag.DOCS))
    for scores in channels.values():
        for pos, i in enumerate(np.argsort(-scores, kind="stable"), 1):
            if scores[i] > 0:
                fused[i] += 1/(10+pos)
    channels["RRF"] = fused
    keys = list(rag.DOCS)
    result = {name: [keys[i] for i in np.argsort(-scores, kind="stable") if scores[i] > 0][:3]
              for name, scores in channels.items()}
    result["service"] = rag.retrieve(query)
    return result


async def main(live):
    from policy_eval import RULES, CASES, PARAPHRASES, NEGATIVE
    known = {x for group in CASES.values() for x in group} | set(NEGATIVE) | {q for q, _ in PARAPHRASES}
    rows = [dict(question=q, gold=k, **rank(q)) for k, group in QUESTIONS.items() for q in group]
    assert len({r["question"] for r in rows} - known) == 52
    positive = [r for r in rows if r["gold"] != "unknown"]
    for name in ("BM25","LSA","RRF","service"):
        print(name, *(sum(r["gold"] in r[name][:k] for r in positive) for k in (1,3)), len(positive))
    if not live:
        return
    import glm_benchmark
    from agents.aftersales_agent.inquiry import answer_policy
    for row in rows:
        reply, refs, mode = await answer_policy(row["question"], RULES, {"configurable":{"model":"openai-compatible","policy_pool":"filtered"}})
        row.update(selected=[r["id"] for r in refs], mode=mode)
        print(row["question"], row["selected"], mode, flush=True)
    negative = [r for r in rows if r["gold"] == "unknown"]
    print("exact", sum(r["selected"] == [r["gold"]] for r in positive),
          "false refusals", sum(not r["selected"] for r in positive),
          "correct refusals", sum(not r["selected"] for r in negative),
          "fallback", sum(r["mode"] == "fallback" for r in rows))
    with (ROOT / "docs/policy-supported.csv").open("w", encoding="utf8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow({k: "|".join(v) if isinstance(v, list) else v for k,v in r.items()})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    asyncio.run(main(parser.parse_args().live))
