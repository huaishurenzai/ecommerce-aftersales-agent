"""Integration checks on the private database created by refund_stream_test."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from time import perf_counter
import requests


def database(connect, sql):
    sql("CREATE TABLE counters (id INT PRIMARY KEY, v INT NOT NULL) ENGINE=InnoDB")
    sql("INSERT INTO counters VALUES (1,0)")
    read = "SELECT v FROM counters WHERE id=1"
    for level, expected in [("REPEATABLE READ", [0, 0, 1]), ("READ COMMITTED", [0, 1, 1])]:
        sql("UPDATE counters SET v=0")
        with connect() as db, db.cursor() as c:
            c.execute("SET TRANSACTION ISOLATION LEVEL " + level)
            db.begin()
            c.execute(read)
            values = [c.fetchone()[0]]
            sql("UPDATE counters SET v=1")
            for query in [read, read + " FOR UPDATE"]:
                c.execute(query)
                values.append(c.fetchone()[0])
            db.commit()
            assert values == expected
            print(level, values)
    for workers in (1, 8):
        for cas in (False, True):
            sql("UPDATE counters SET v=0")
            start = Barrier(workers, timeout=15)

            def increment(_):
                retries = 0
                with connect() as db, db.cursor() as c:
                    start.wait()
                    for _ in range(80 // workers):
                        while True:
                            if not cas:
                                db.begin()
                            c.execute(read if cas else read + " FOR UPDATE")
                            v = c.fetchone()[0]
                            if c.execute("UPDATE counters SET v=v+1 WHERE id=1 AND v=%s", (v,)):
                                if not cas:
                                    db.commit()
                                break
                            retries += 1
                return retries

            with ThreadPoolExecutor(workers) as pool:
                t = perf_counter()
                retries = sum(pool.map(increment, range(workers)))
                assert sql(read) == (80,)
                print("CAS" if cas else "row lock", workers, retries, "retries", round(1000*(perf_counter()-t)), "ms")
    sql("CREATE TABLE history_test LIKE aftersales_tickets")
    sql("ALTER TABLE history_test ADD INDEX by_order(order_id), DROP INDEX idx_ticket_history")
    with connect() as db, db.cursor() as c:
        c.execute("SHOW COLUMNS FROM history_test")
        cols = [r[0] for r in c.fetchall()]
        expr = ["concat('test',n)" if k in ('ticket_id','request_id') else
                "concat('order',n%50)" if k == 'order_id' else "t."+k for k in cols]
        c.execute("INSERT INTO history_test WITH RECURSIVE seq AS (SELECT 1 n UNION ALL SELECT n+1 FROM seq WHERE n<1000) SELECT "
                  + ",".join(expr) + " FROM seq CROSS JOIN (SELECT * FROM aftersales_tickets LIMIT 1) t")
        assert c.rowcount == 1000
        query = "SELECT * FROM history_test WHERE order_id='order1' ORDER BY created_at,ticket_id"
        for indexed in (False, True):
            if indexed:
                c.execute("ALTER TABLE history_test ADD INDEX idx_ticket_history(order_id,created_at,ticket_id), DROP INDEX by_order")
            c.execute("ANALYZE TABLE history_test")
            c.execute("EXPLAIN " + query)
            plan = dict(zip([d[0] for d in c.description], c.fetchone()))
            print(plan["key"], plan["rows"], plan["Extra"])
            assert ("filesort" in (plan["Extra"] or "")) != indexed
            c.execute("EXPLAIN ANALYZE " + query)
            print(c.fetchone()[0])


def check(connect, sql, base, peer, redis, wait):
    user, order = "U-1001", "ORD-20261201-001"
    def history(server):
        r = requests.get(server.replace("/tickets", f"/orders/{order}/refund-history"),
                         params={"userId": user}, timeout=10)
        r.raise_for_status()
        return r.json()["tickets"]
    body = dict(requestId="audit-a", userId=user, orderId=order, orderItemId="ITEM-001-A",
                quantity=1, reasonCode="DAMAGED", reasonDetail="test")
    assert not history(base)
    basic = "refund:basic:" + order
    assert 0 < redis.ttl(basic) <= 180
    url = base.replace("/tickets", "/orders/missing/refund-history")
    for _ in range(2):
        assert requests.get(url, params={"userId":user},timeout=10).status_code == 404
    assert redis.get("refund:basic:missing") == "null" and 0 < redis.ttl("refund:basic:missing") <= 10
    assert requests.get(base.replace("/tickets", "/rules/partial-refund"),timeout=10).ok
    assert list(redis.scan_iter("refund:rules:*"))
    key = f"refund:names:6:{user}:{order}"
    assert 0 < redis.ttl(key) <= 300
    sql("UPDATE order_items SET product_name='changed' WHERE order_item_id='ITEM-001-A'")
    r = requests.post(base, json=body, timeout=10)
    assert r.ok, r.text
    assert not redis.exists(basic)
    ticket = r.json()["ticketId"]
    assert r.json()["version"] == 0
    assert history(peer)[0]["productName"] != "changed"
    redis.delete(key)
    assert history(base)[0]["productName"] != "changed"
    print("PASS shared and local product cache, live history")

    def approve(server, version):
        return requests.post(server + "/" + ticket + "/review", timeout=15,
                             json=dict(decision="APPROVE", reviewer="agent", version=version))
    assert approve(base, 8).status_code == 409
    gate = Barrier(2, timeout=10)
    def simultaneous(server):
        gate.wait()
        return approve(server, 0).status_code
    with ThreadPoolExecutor(2) as pool:
        codes = sorted(pool.map(simultaneous, [base, peer]))
    assert codes == [200, 409], codes
    wait(lambda: sql("SELECT status,version FROM aftersales_tickets WHERE ticket_id=%s", (ticket,)) == ("REFUNDED", 2))
    assert sql("SELECT COUNT(*) FROM refund_outbox WHERE biz_id=%s AND status='DONE'", (ticket,)) == (1,)
    print("PASS two reviewers", codes, "version 2, one completed refund task")

    def submit(i):
        return requests.post(base if i%2 else peer, json=dict(body, requestId=f"rate-{i}"), timeout=15).status_code
    with ThreadPoolExecutor(16) as pool:
        codes = list(pool.map(submit, range(16)))
    assert codes.count(429) == 15 and sum(x < 300 for x in codes) == 1, codes
    assert requests.post(peer, json=body, timeout=10).json()["idempotentReplay"]
    print("PASS 15/16 limited, committed replay accepted")
    second = sql("SELECT ticket_id FROM aftersales_tickets WHERE status='PENDING_REVIEW' AND order_id=%s", (order,))[0]
    r = requests.post(peer + "/" + second + "/review", timeout=15,
                      json=dict(decision="APPROVE", reviewer="agent", version=0))
    assert r.ok
    done = "SELECT status FROM refund_outbox WHERE biz_id=%s"
    wait(lambda: sql(done, (second,)) == ("DONE",))
    balance = "SELECT refunded_amount_cents,reserved_amount_cents FROM orders WHERE order_id=%s"
    assert sql(balance, (order,)) == (12000, 0)
    # Recreate pending deliveries without changing the already committed refunds.
    sql("UPDATE refund_outbox SET status='PENDING', next_retry_time=UNIX_TIMESTAMP(NOW(3))*1000+2000")
    with connect() as owner, owner.cursor() as cursor:
        owner.begin()
        cursor.execute("SELECT biz_id FROM refund_outbox ORDER BY biz_id LIMIT 1 FOR UPDATE")
        locked = cursor.fetchone()[0]
        free = second if locked == ticket else ticket
        wait(lambda: sql(done, (free,)) == ("DONE",), 8)
        assert sql(done, (locked,)) == ("PENDING",)
        owner.commit()
    wait(lambda: sql(done, (locked,)) == ("DONE",))
    assert sql(balance, (order,)) == (12000, 0)
    print("PASS locked first task skipped, both replayed, total unchanged")
    database(connect, sql)
