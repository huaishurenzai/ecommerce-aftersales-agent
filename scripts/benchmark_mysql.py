"""Run via refund_stream_test.py --mysql-bench in a disposable MySQL instance."""
from pathlib import Path
from statistics import median
from time import perf_counter


def benchmark(cur):
    cur.execute("SELECT DATABASE(), VERSION()")
    name, version = cur.fetchone()
    assert name == "refund_test"
    cur.execute("CREATE TEMPORARY TABLE seq (n INT PRIMARY KEY)")
    cur.execute("""INSERT INTO seq WITH RECURSIVE digits AS
        (SELECT 0 d UNION ALL SELECT d+1 FROM digits WHERE d<999)
        SELECT a.d*1000+b.d FROM digits a CROSS JOIN digits b WHERE a.d<200""")
    cur.execute("""INSERT INTO orders(order_id,user_id,status,paid_amount_cents)
        SELECT concat('o',n),concat('u',n%1000),'DELIVERED',1500 FROM seq""")
    cur.execute("""INSERT INTO order_items(order_id,order_item_id,sku_id,product_name,quantity,
        unit_price_cents,paid_amount_cents)
        SELECT concat('o',n),concat('i',n),'sku','杯刷',1,1500,1500 FROM seq""")
    cur.execute("""INSERT INTO aftersales_tickets(ticket_id,request_id,request_hash,user_id,order_id,
        order_item_id,quantity,refund_amount_cents,reason_code,status,created_at)
        SELECT concat('t',n),concat('r',n),sha2(concat('r',n),256),concat('u',n%1000),
        concat('o',n),concat('i',n),1,1500,'WRONG_ITEM',
        IF(n%13=0,'APPROVED','REFUNDED'),NOW()-INTERVAL n SECOND FROM seq""")
    cur.execute("""INSERT INTO refund_outbox(biz_id,payload,status,next_retry_time)
        SELECT concat('t',n),JSON_OBJECT('ticket',concat('t',n)),
        IF(n%13=0,'PENDING','DONE'),n FROM seq""")
    queries = [
        ("aftersales_tickets","idx_ticket_recent","ticket_id,created_at",
         "user_id='u23' AND status='REFUNDED' ORDER BY created_at DESC,ticket_id DESC LIMIT 20"),
        ("refund_outbox","idx_refund_due","biz_id",
         "status='PENDING' AND next_retry_time<=180000 ORDER BY next_retry_time,biz_id LIMIT 50"),
        ("order_items","idx_item_order","order_item_id,sku_id","order_id='o128456'")]
    lines = ["# MySQL 联合索引测试", "",
             f"MySQL {version}。订单、商品明细、退款工单、消息各 200,000 条。每种查询预热一次，取随后五次读取全部结果的耗时中位数。对照查询使用 IGNORE INDEX。rows 为优化器估算值。", "",
             "|表|模式|type|key|rows|Extra|中位数（毫秒）|","|---|---|---|---|---:|---|---:|"]
    for table,index,fields,condition in queries:
        cur.execute(f"ANALYZE TABLE {table}")
        cur.fetchall()
        cur.execute(f"SELECT COUNT(*) FROM {table}")
        assert cur.fetchone()[0] == 200000
        for ignore in [True, False]:
            hint = f"IGNORE INDEX ({index})" if ignore else ""
            query = f"SELECT {fields} FROM {table} {hint} WHERE {condition}"
            cur.execute("EXPLAIN " + query)
            plan = dict(zip([d[0] for d in cur.description],cur.fetchone()))
            times = []
            for _ in range(6):
                start = perf_counter()
                cur.execute(query)
                rows = cur.fetchall()
                times.append((perf_counter()-start)*1000)
            assert rows
            if ignore:
                expected = rows
            else:
                assert expected == rows and plan["key"] == index, plan
            mode = "忽略索引" if ignore else "使用索引"
            values = [table,mode,plan["type"],plan["key"] or "无",plan["rows"],
                      plan["Extra"] or "无",f"{median(times[1:]):.3f}"]
            lines.append("|"+"|".join(map(str,values))+"|")
    lines += ["", "## 查询条件", ""] + [f"- `{q[0]}` 使用 `{q[3]}`" for q in queries]
    (Path(__file__).resolve().parents[1]/"docs/benchmark_mysql.md").write_text("\n".join(lines)+"\n",encoding="utf8")
    print("PASS MySQL EXPLAIN and result equivalence")
