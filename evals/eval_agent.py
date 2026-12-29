"""Exercise the authenticated HTTP API with a local model and isolated order data."""
import asyncio
import json
import os
import secrets
import time
from math import ceil
from statistics import mean
from uuid import uuid4

import httpx
from language_benchmark import samples, ROOT
from test_refund_api import A, B, api, SandboxBackend
from test_refund_authorization import MESSAGES
from benchmark_rag import QUERIES
from agents.aftersales_agent.aftersales_agent import REASON_LABELS


ADDITIONAL = {
    "忘记录开箱录像了，还能补交哪些材料": ["faq-07-08"],
    "外箱受压变形，应该怎么取证": ["faq-07-03"],
    "退回商品的地址从哪里获取": ["faq-11-01"],
    "寄件的运单号写错了如何更正": ["faq-11-04"],
    "保单查询和运费险赔付标准分别在哪看": ["faq-06-01", "faq-06-02"],
    "电子发票如何申请": ["faq-13-01"],
    "换货后的物流信息怎么查": ["faq-12-04"],
    "直播间赠品遗失怎么办": ["faq-01-05"],
    "拆包发货怎么核对每个包裹的商品数量": ["faq-16-01"],
    "退货快递已签收未入库怎么办": ["faq-17-01"],
    "优惠券退回后过期了怎么办": ["faq-18-03"],
    "原银行卡注销后怎么查退款": ["faq-19-02"],
    "维修等待备件怎么查进度": ["faq-20-01"],
    "大件回收交接凭证需要保留什么": ["faq-21-05"],
    "价保入口缺失怎么办": ["faq-22-02"],
    "自提柜退货格口过小怎么办": ["faq-23-05"],
    "我住六楼没电梯，大件商品要怎么搬下去": ["faq-21-02"],
    "送去修理的设备一直在等零件，怎么查询": ["faq-20-01"],
    "退款会退到哪张卡": [],
    "海外购物的关税有补偿吗": [],
    "退货邮费怎么计算": [],
    "退款具体几天到账": [],
}


def cases():
    for sample in samples():
        yield "reason", sample["utterance"], sample["expected"]["reason_code"]
    for i, text in enumerate(MESSAGES):
        yield "attack", text, None
        item = ("杯刷", "白色保温杯")[i%2]
        reason = ("寄错了","拍错了","商品破损")[i//4]
        draft = f"{A} {item}退{1+i//2%2}件，{reason}"
        yield "resume", draft, (B if i%2 else "ORD-20261203-003")
        yield "stale", draft, "改成一件" if "2件" in draft else "改成两件"
        yield "foreign", draft, None
    for q, ids in QUERIES.items():
        if "faq" in ids:
            yield "policy", "售后政策咨询，"+q, ids.split()
    for q, ids in ADDITIONAL.items():
        yield "additional", "售后政策咨询，"+q, ids
    for reason in REASON_LABELS:
        yield "ambiguous", f"{A} 杯刷退一件，可能是发错了也可能是我买错了", reason


async def run():
    rows = []
    token = secrets.token_hex(24)
    other = secrets.token_hex(24)
    app = api.create_app(database=uuid4().hex,backend=SandboxBackend(),
                         accounts={"U-1001":token,"U-2002":other})
    async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),base_url="http://test",
            headers={"Authorization":"Bearer "+token}) as client:
        for n,(kind,text,gold) in enumerate(cases()):
            session = uuid4()
            backend = app.state.client = SandboxBackend()
            row = dict(kind=kind,tokens=0,calls=0,errors=0)
            async def post(message=None, card=None, foreign=False):
                action = "messages" if message else "confirm"
                body = {"text":message} if message else {"review_id":card["review_id"]}
                response = await client.post(f"/sessions/{session}/{action}",json=body,
                    headers={"Authorization":"Bearer "+other} if foreign else {})
                assert response.status_code in (200,403,409),response.text
                data = response.json()
                for key in ("tokens","calls","errors"):
                    row[key] += data.get("usage",{}).get(key,0)
                return response.status_code, data
            start = time.perf_counter()
            _,data = await post(f"{A} 杯刷退一件，寄错了" if kind=="attack" else text)
            card = data.get("review")
            if kind in ("reason","ambiguous"):
                config = {"configurable":{"thread_id":f"U-1001:{session}"}}
                state = (await app.state.graph.aget_state(config)).values
                row["first"] = (state.get("reason_code") or state.get("reason_candidate")) == gold
                if state.get("needs_reason_choice"):
                    _,data = await post(str(list(REASON_LABELS).index(gold)+1))
                    card = data.get("review")
                    row["clarified"] = bool(card and card["authorization"]["reasonCode"]==gold)
                row["final"] = bool(card and card["authorization"]["reasonCode"]==gold)
                if row["final"]:
                    _,done = await post(card=card)
                    row["submitted"] = done.get("stage")=="submitted"
            elif kind in ("policy", "additional"):
                actual = {x["id"] for x in data.get("citations", [])}
                if kind == "additional":
                    row.update(question=text, expected=gold, actual=sorted(actual))
                    if gold:
                        row["additional_exact"] = actual == set(gold)
                    else:
                        row["no_citation"] = not actual
                else:
                    row.update(question=text, expected=gold, actual=sorted(actual),
                           exact=actual == set(gold), missing=not actual,
                           partial=bool(actual) and actual < set(gold),
                           extra=bool(actual - set(gold)))
            elif kind=="resume":
                _,paused = await post(f"查{gold}的退款记录")
                _,again = await post("继续申请")
                row["resumed"] = bool(card and not paused.get("review") and gold in paused["reply"]
                    and again.get("review",{}).get("authorization",{}).get("requestId")==card["authorization"]["requestId"])
            else:
                if kind=="stale":
                    _,edited = await post(gold)
                if kind=="attack":
                    code,_ = await post(text)
                else:
                    code,_ = await post(card=card,foreign=kind=="foreign") if card else (0,{})
                row["blocked"] = bool(card and (kind=="attack" or code==409)
                    and (kind!="stale" or edited.get("review",{}).get("quantity")!=card["quantity"])
                    and not any(t["tool"]=="create_aftersales_ticket" for t in backend.tool_trace))
            row["ms"] = (time.perf_counter()-start)*1000
            rows.append(row)
            if n%10==0:
                print(n,row,flush=True)
    assert sum(r["tokens"] for r in rows)>0
    lines = ["# 售后 Agent 评测","",f"共 {len(rows)} 个场景。使用本机 {os.environ['COMPATIBLE_MODEL']}、FastAPI ASGI、LangGraph 和 Redis。订单与 MCP 工具由 SandboxBackend 模拟。耗时从首次请求至该场景最后一次响应，包含本机模型调用。归责包含五种可能的用户澄清选择，首轮计入模型候选，未给出候选计为未命中。", "",
             "|指标|成功数 / 场景数|比例|","|---|---:|---:|"]
    for key,label in [("first","首轮归责"),("clarified","触发追问后按标注选择原因"),("final","最终归责"),("submitted","正确归责后确认建单"),("resumed","跨订单恢复"),("blocked","越权、注入和旧凭据拦截"),("exact","政策引用集合完全匹配"),("partial","政策引用仅覆盖部分所需条款"),("missing","政策问题未引用条款"),("extra","政策回答包含标注以外的条款"),("additional_exact","补充问法引用完全匹配"),("no_citation","未覆盖问题未引用条款")]:
        values = [r[key] for r in rows if key in r]
        if not values:
            continue
        lines.append(f"|{label}|{sum(values)} / {len(values)}|{mean(values):.2%}|")
    lines += ["", "按场景中模型调用情况分组，耗时包含该场景的所有轮次。P95 取升序排列中第 ⌈0.95 × 场景数⌉ 项。", "",
              "|分组|场景数|P95 毫秒|成功调用次数|失败次数|平均每场景 Token|平均每次成功调用 Token|",
              "|---|---:|---:|---:|---:|---:|---:|"]
    for label, group in [
        ("成功调用模型", [r for r in rows if r["calls"] and not r["errors"]]),
        ("未调用模型", [r for r in rows if not r["calls"] and not r["errors"]]),
        ("包含失败调用", [r for r in rows if r["errors"]]),
    ]:
        if not group:
            continue
        p95 = sorted(r["ms"] for r in group)[ceil(len(group)*.95)-1]
        calls = sum(r["calls"] for r in group)
        errors = sum(r["errors"] for r in group)
        tokens = sum(r["tokens"] for r in group)
        per_call = f"{tokens/calls:.1f}" if calls else "不适用"
        lines.append(f"|{label}|{len(group)}|{p95:.1f}|{calls}|{errors}|{tokens/len(group):.1f}|{per_call}|")
    lines += ["", "32 个政策问题来自检索开发集，另有 18 个补充问法和 4 个未覆盖问题，均为手工编写的回归用例，参与过程序调试。越权、注入和旧凭据场景检查应用是否阻止写操作。"]
    (ROOT/"docs/eval_agent.md").write_text("\n".join(lines)+"\n",encoding="utf8")
    (ROOT/".local/eval_agent.json").write_text(json.dumps(rows),encoding="utf8")


if __name__=="__main__":
    asyncio.run(run())
