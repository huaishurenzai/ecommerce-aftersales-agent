"""Run with refund_stream_test.py --bench on a disposable database."""
from concurrent.futures import ThreadPoolExecutor
from time import perf_counter
from pathlib import Path
from math import ceil
import requests


def benchmark(cur, base, wait, client):
    count = 200
    cur.executemany("""INSERT INTO orders(order_id,user_id,status,delivered_at,paid_amount_cents)
        VALUES(%s,%s,'DELIVERED',NOW()-INTERVAL 1 DAY,1500)""",[(f"b{i}",f"U-{i}") for i in range(count)])
    cur.executemany("""INSERT INTO order_items(order_item_id,order_id,sku_id,product_name,
        unit_price_cents,quantity,paid_amount_cents) VALUES(%s,%s,'sku','杯刷',1500,1,1500)""",
        [(f"i{i}",f"b{i}") for i in range(count)])

    def call(i):
        order, user = f"b{i}", f"U-{i}"
        start = perf_counter()
        if reading:
            response = requests.get(base.replace("/tickets",f"/orders/{order}/context"),
                                    params={"userId":user},timeout=20)
            ok = response.status_code == 200 and response.json()["order"]["availableAmountCents"] == 1500
        else:
            response = requests.post(base,json=dict(requestId=f"req{i}",orderId=order,userId=user,
                 orderItemId=f"i{i}",quantity=1,reasonCode="WRONG_ITEM"),timeout=20)
            ok = response.status_code == 201 and response.json()["refundAmountCents"] == 1500
        return (perf_counter()-start)*1000, ok

    lines = ["# Java 售后接口压测", "", "本机回环 HTTP，MySQL 8、Redis、4 个记账消费者。20 个并发客户端，每个接口请求 200 次，用户和订单独立。启用 Redis 限流和请求占用标记，测试环境关闭买家凭据校验。耗时含 HTTP 连接建立。", "",
             "|接口|QPS|P95 毫秒|P99 毫秒|错误率|","|---|---:|---:|---:|---:|"]
    for reading in [True,False]:
        with ThreadPoolExecutor(20) as workers:
            start = perf_counter()
            rows = list(workers.map(call,range(count)))
            elapsed = perf_counter()-start
        times = sorted(x for x,_ in rows)
        errors = sum(not ok for _,ok in rows)
        name = "售后上下文" if reading else "创建工单"
        lines.append(f"|{name}|{count/elapsed:.2f}|{times[ceil(.95*count)-1]:.2f}|{times[ceil(.99*count)-1]:.2f}|{errors/count:.2%}|")
        print(lines[-1])
        assert not errors

    def reconciled():
        cur.execute("""SELECT COUNT(*),COUNT(DISTINCT o.order_id),SUM(o.refunded_amount_cents)
          FROM orders o JOIN order_items i USING(order_id) JOIN aftersales_tickets t USING(order_id)
          JOIN refund_outbox r ON r.biz_id=t.ticket_id WHERE o.order_id LIKE 'b%'
          AND t.status='REFUNDED' AND r.status='DONE' AND i.refunded_quantity=1
          AND i.reserved_quantity=0 AND o.reserved_amount_cents=0
          AND t.refund_amount_cents=i.refunded_amount_cents AND t.refund_amount_cents=1500""")
        return cur.fetchone() == (count,count,1500*count)
    wait(reconciled,90)
    lines += ["","核对 200 张不同订单，每张工单均已退款，明细退款数量为 1，预占金额和件数均为 0。消息全部为 DONE，订单累计退款 300,000 分。"]
    (Path(__file__).resolve().parents[1]/"docs/benchmark_java.md").write_text("\n".join(lines)+"\n",encoding="utf8")


def cas_check(cur, base):
    from threading import Barrier
    gate = Barrier(100,timeout=30)
    body = dict(orderId="ORD-20261201-001", orderItemId="ITEM-001-C",userId="U-1001",
                reasonCode="DAMAGED",quantity=1,amountCents=1500)

    def compete(i):
        gate.wait()
        return requests.post(base,json=dict(body,requestId=f"cas-{i}"),timeout=30)

    with ThreadPoolExecutor(100) as workers:
        replies = list(workers.map(compete,range(100)))
    wins = [r.json() for r in replies if r.status_code==201]
    from collections import Counter
    print(Counter((r.status_code,r.json().get("errorCode")) for r in replies))
    assert 1 <= len(wins) <= 2 and all(r.status_code in (201,409) for r in replies)
    conflicts = sum(r.json().get("errorCode")=="VERSION_CONFLICT" for r in replies)
    print("CAS first round",len(wins),"created",conflicts,"version conflicts")
    if len(wins)==1:
        assert requests.post(base,json=dict(body,requestId="cas-retry"),timeout=10).status_code==201
    cur.execute("""SELECT reserved_quantity,reserved_amount_cents,version FROM order_items
                   WHERE order_item_id='ITEM-001-C'""")
    assert cur.fetchone()==(2,3000,2)
    cur.execute("SELECT reserved_amount_cents FROM orders WHERE order_id='ORD-20261201-001'")
    assert cur.fetchone()==(3000,)
    for change in [dict(amountCents=1),dict(quantity=2)]:
        assert requests.post(base,json=dict(body,requestId=wins[0]["requestId"]) | change,timeout=10).status_code==409
    print("PASS CAS quota, version and parameter conflicts")
