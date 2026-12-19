"""Run against private, disposable MySQL 8 and Redis processes on loopback."""
import concurrent.futures
import json
import math
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from statistics import median

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ROOT / ".local"
sys.path.insert(0, str(LOCAL / "async-libs"))
import pymysql
import redis
import requests


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait(check, timeout=45):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            if check():
                return
        except (requests.ConnectionError, redis.ConnectionError, pymysql.OperationalError):
            pass
        time.sleep(.15)
    raise TimeoutError(check)


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def run(stack, tmp):
    def launch(name, args, **kwargs):
        log = stack.enter_context((LOCAL / ("stream-" + name + ".log")).open("wb"))
        proc = subprocess.Popen(args, cwd=tmp, stdout=log, stderr=subprocess.STDOUT,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **kwargs)
        stack.callback(stop, proc)
        return proc

    sql_port, http, queue = port(), port(), port()
    assert len({sql_port, http, queue}) == 3
    password = secrets.token_hex(16)
    data = tmp / "mysql"
    cmd = [shutil.which("mysqld"), "--no-defaults", f"--datadir={data}"]
    subprocess.run(cmd + ["--initialize-insecure"], cwd=tmp, check=True)
    init = tmp / "init.sql"
    init.write_text("CREATE DATABASE refund_test;\n"
                    f"ALTER USER 'root'@'localhost' IDENTIFIED WITH mysql_native_password BY '{password}';\n",
                    encoding="ascii")
    monitor = ["--no-monitor"] if os.name == "nt" else []
    mysql = launch("mysql", cmd + monitor + ["--bind-address=127.0.0.1", "--mysqlx=OFF", "--console",
                                           f"--init-file={init}", f"--port={sql_port}"])

    def connect():
        return pymysql.connect(host="127.0.0.1", port=sql_port, user="root", password=password,
                               database="refund_test", autocommit=True)
    wait(lambda: connect().close() is None)
    db = stack.enter_context(connect())
    cur = stack.enter_context(db.cursor())

    def shutdown():
        cur.execute("SHUTDOWN")
        mysql.wait(20)

    stack.callback(shutdown)

    def sql(query, args=None):
        cur.execute(query, args)
        return cur.fetchone()

    base = f"http://127.0.0.1:{http}/api/tickets"
    stream = "refund-test"
    group = "refund-workers"
    url = f"jdbc:mysql://127.0.0.1:{sql_port}/refund_test?useSSL=false&serverTimezone=Asia/Shanghai"
    env = dict(os.environ, AFTERSALES_PORT=str(http), AFTERSALES_DB_URL=url,
               AFTERSALES_DB_USER="root", AFTERSALES_DB_PASSWORD=password,
               SPRING_PROFILES_ACTIVE="local",
               REFUND_ASYNC_ENABLED="false" if {"--inquiry-only", "--review-only"}.intersection(sys.argv) else "true",
               REFUND_ASYNC_REDIS_URI=f"redis://127.0.0.1:{queue}", REFUND_ASYNC_STREAM=stream,
               REFUND_ASYNC_WORKERS="4", NO_PROXY="localhost,127.0.0.1")
    jar = next((ROOT / "aftersales-service/target").glob("aftersales-service-*.jar"))
    java_args = [Path(os.environ["JAVA_HOME"]) / "bin" / "java", "-jar", jar]
    if "--boost" in sys.argv:
        env.update(REFUND_TRAFFIC_ENABLED="true", REFUND_TRAFFIC_LIMIT="2")
        server = os.environ.get("REDIS_SERVER") or shutil.which("redis-server")
        launch("redis", [server, "--bind", "127.0.0.1", "--port", str(queue), "--save", "",
                         "--appendonly", "no"])
        client = redis.Redis(host="127.0.0.1", port=queue, decode_responses=True)
        wait(client.ping)
        stack.callback(client.close)
    if "--ack-crash" in sys.argv:
        from refund_ack_test import start_ack_hold
        server = os.environ.get("REDIS_SERVER") or shutil.which("redis-server")
        launch("redis", [server, "--bind", "127.0.0.1", "--port", str(queue), "--save", "",
                         "--appendonly", "no"])
        client = redis.Redis(host="127.0.0.1", port=queue, decode_responses=True)
        wait(client.ping)
        stack.callback(client.close)
        proxy, held, release = start_ack_hold(stack, queue)
        worker = launch("java", java_args, env=dict(env, REFUND_ASYNC_REDIS_URI=f"redis://127.0.0.1:{proxy}"))
    else:
        launch("java", java_args, env=env)
    wait(lambda: requests.get(base + "/TKT-20261205-0001", timeout=3).ok, 90)
    sql("UPDATE orders SET delivered_at=NOW() - INTERVAL 1 DAY")

    if "--boost" in sys.argv:
        from boost_checks import check
        with socket.socket() as sock:
            for other in range(31000, 32000):
                try:
                    sock.bind(("127.0.0.1", other))
                    break
                except OSError:
                    continue
            else:
                raise RuntimeError("No free peer port")
        launch("java-peer", java_args, env=dict(env, AFTERSALES_PORT=str(other), SPRING_SQL_INIT_MODE="never"))
        peer = f"http://127.0.0.1:{other}/api/tickets"
        wait(lambda: requests.get(peer + "/TKT-20261205-0001", timeout=3).ok, 90)
        check(connect, sql, base, peer, client, wait, stream)
        return
    if "--review-only" in sys.argv:
        import uuid
        api_port = port()
        key = secrets.token_hex(32)
        home = ROOT / "agent-service-toolkit"
        python = home / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        api_env = dict(os.environ, REFUND_PORT=str(api_port), REFUND_HOST="127.0.0.1",
                       REFUND_ACCOUNTS=json.dumps({"U-1001": key}), SQLITE_DB_PATH=str(tmp / "test.sqlite"),
                       AFTERSALES_JAVA_BASE_URL=f"http://127.0.0.1:{http}",
                       COMPATIBLE_MODEL="offline", COMPATIBLE_BASE_URL="http://127.0.0.1:1/v1",
                       COMPATIBLE_API_KEY="offline", NO_PROXY="localhost,127.0.0.1")
        api = launch("review", [python, home / "src/run_refund_api.py"], env=api_env)
        url = f"http://127.0.0.1:{api_port}"
        def ready():
            if api.poll() is not None:
                raise RuntimeError("See .local/stream-review.log")
            return requests.get(url + "/ready", timeout=5).status_code == 204
        wait(ready, 240)
        session = url + "/sessions/" + str(uuid.uuid4())
        def send(action, data, expected=200):
            res = requests.post(session + "/" + action, json=data, timeout=120,
                                headers={"Authorization": "Bearer " + key})
            assert res.status_code == expected, (res.status_code, res.text)
            return res.json()
        policy = send("messages", {"text": "退款规则是什么？"})
        assert "15 天" in policy["reply"] and "¥100.00" in policy["reply"], policy
        assert "amount" in {ref["id"] for ref in policy["citations"]}
        print("PASS API policy citations and Java thresholds")
        old = send("messages", {"text": "ORD-20261201-001 杯刷退一件，寄错了"})["review"]
        new = send("messages", {"text": "改成两件"})["review"]
        assert (old["amount_cents"], new["amount_cents"]) == (1500, 3000)
        assert new["changes"] == {"quantity": {"from": 1, "to": 2},
                                  "amount_cents": {"from": 1500, "to": 3000}}
        send("confirm", {"review_id": old["review_id"]}, 409)
        assert sql("SELECT COUNT(*) FROM aftersales_tickets WHERE order_id='ORD-20261201-001'") == (0,)
        result = send("confirm", {"review_id": new["review_id"]})
        assert result["stage"] == "submitted"
        send("confirm", {"review_id": new["review_id"]}, 409)
        assert sql("""SELECT COUNT(*),SUM(refund_amount_cents) FROM aftersales_tickets
                      WHERE order_id='ORD-20261201-001'""") == (1, 3000)
        assert result["trace_id"] in (LOCAL / "stream-java.log").read_text(encoding="utf8", errors="replace")
        exercise_diagnosis(http, sql, send)
        print("PASS HTTP, SQLite, stdio MCP, Java, MySQL, stale/replayed 409, one 3000-cent ticket, trace")
        return

    if "--inquiry-only" in sys.argv:
        before = sql("SELECT COUNT(*) FROM aftersales_tickets")
        python = ROOT / "agent-service-toolkit/.venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        subprocess.run([python, "-X", "utf8", ROOT / "evals/inquiry_integration.py", str(http)],
                       cwd=ROOT, check=True, timeout=180)
        assert sql("SELECT COUNT(*) FROM aftersales_tickets") == before
        assert sql("SELECT COUNT(*) FROM refund_outbox") == (0,)
        print("PASS unchanged ticket count and empty outbox")
        return

    def post(path, body):
        res = requests.post(base + path, json=body, timeout=20)
        if not res.ok:
            raise RuntimeError(res.status_code, res.text)
        return res.json()

    def create(key, order="ORD-20261201-001", item="ITEM-001-C", reason="WRONG_ITEM"):
        return post("", dict(requestId=key, userId="U-1001", orderId=order, orderItemId=item,
                             quantity=1, reasonCode=reason, reasonDetail="test"))["ticketId"]

    def state(ticket):
        return sql("SELECT state, failures FROM refund_outbox WHERE ticket_id=%s", (ticket,))

    if "--ack-crash" in sys.argv:
        sql("CREATE TABLE refund_changes (amount BIGINT NOT NULL)")
        sql("""CREATE TRIGGER audit_refund AFTER UPDATE ON orders FOR EACH ROW
               INSERT INTO refund_changes(amount) VALUES (NEW.refunded_amount_cents-OLD.refunded_amount_cents)""")
        ticket = create("post-commit-crash")
        assert held.wait(45), "XACK not observed"

        def check_balance():
            assert state(ticket) == ("DONE", 0)
            assert sql("SELECT status FROM aftersales_tickets WHERE ticket_id=%s", (ticket,)) == ("REFUNDED",)
            assert sql("SELECT reserved_amount_cents,refunded_amount_cents FROM orders WHERE order_id='ORD-20261201-001'") == (0, 1500)
            assert sql("SELECT COUNT(*),SUM(amount) FROM refund_changes WHERE amount<>0") == (1, 1500)

        check_balance()
        assert client.xpending(stream, group)["pending"] == 1
        assert client.xrange(stream)[0][1]["ticket"] == ticket
        stop(worker)
        release.set()
        assert client.xpending(stream, group)["pending"] == 1
        launch("java-restarted", java_args, env=env)
        wait(lambda: client.xpending(stream, group)["pending"] == 0 and client.xlen(stream) == 0, 100)
        check_balance()
        print("PASS post-commit crash: pending 1 -> 0, one balance change, 1500 cents, DONE")
        return

    sql("""CREATE TRIGGER reject_job BEFORE INSERT ON refund_outbox FOR EACH ROW
           SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='task write unavailable'""")
    try:
        create("rollback")
    except RuntimeError as error:
        assert error.args[0] == 500
    else:
        raise AssertionError("Ticket unexpectedly committed")
    assert sql("SELECT COUNT(*) FROM aftersales_tickets WHERE request_id='rollback'") == (0,)
    assert sql("SELECT reserved_amount_cents FROM orders WHERE order_id='ORD-20261201-001'") == (0,)
    assert sql("SELECT reserved_quantity FROM order_items WHERE order_item_id='ITEM-001-C'") == (0,)
    sql("DROP TRIGGER reject_job")
    print("PASS outbox insert rollback", flush=True)
    first = create("offline")
    assert state(first) == ("READY", 0)
    manual = create("manual", item="ITEM-001-B")
    post(f"/{manual}/simulate-refund", {})
    pending = create("review", item="ITEM-001-A", reason="DAMAGED")
    assert state(pending) is None
    post(f"/{pending}/review", dict(decision="APPROVE", reviewer="test"))
    assert state(pending) == ("READY", 0)
    # Hold this row for the interrupted consumer test.
    sql("UPDATE refund_outbox SET next_send_ms=9999999999999 WHERE ticket_id=%s", (pending,))
    rejected = create("reject", item="ITEM-001-A", reason="DAMAGED")
    post(f"/{rejected}/review", dict(decision="REJECT", reviewer="test"))
    assert state(rejected) is None
    print("PASS Redis offline, manual refund, review approval and rejection", flush=True)

    server = os.environ.get("REDIS_SERVER") or shutil.which("redis-server")
    launch("redis", [server, "--bind", "127.0.0.1", "--port", str(queue), "--save", "",
                     "--appendonly", "no"])
    client = redis.Redis(host="127.0.0.1", port=queue, decode_responses=True)
    wait(client.ping)
    stack.callback(client.close)
    wait(lambda: state(first) == state(manual) == ("DONE", 0))
    # Deliver to a consumer that exits without acknowledging.
    with client.pipeline() as pipeline:
        pipeline.xadd(stream, {"ticket": pending, "attempt": 0})
        pipeline.xreadgroup(group, "interrupted", {stream: ">"}, count=1)
        _, batch = pipeline.execute()
    assert batch and batch[0][1][0][1]["ticket"] == pending
    wait(lambda: state(pending) == ("DONE", 0), 25)
    for _ in range(16):
        client.xadd(stream, {"ticket": first, "attempt": 0})
    wait(lambda: client.xlen(stream) == 0)
    assert client.xpending(stream, group)["pending"] == 0
    assert sql("SELECT reserved_amount_cents,refunded_amount_cents FROM orders WHERE order_id='ORD-20261201-001'") == (0, 14000)
    print("PASS pending recovery, 16 duplicates, no double refund", flush=True)

    # A trigger simulates a persistent write failure only in this disposable database.
    sql("""CREATE TRIGGER reject_refund BEFORE UPDATE ON aftersales_tickets FOR EACH ROW
           SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='refund unavailable'""")
    bad = create("retry")
    wait(lambda: state(bad) == ("FAILED", 3))
    assert sql("SELECT status FROM aftersales_tickets WHERE ticket_id=%s", (bad,)) == ("APPROVED",)
    assert sql("SELECT reserved_amount_cents FROM orders WHERE order_id='ORD-20261201-001'") == (1500,)
    sql("DROP TRIGGER reject_refund")
    sql("UPDATE refund_outbox SET state='READY',next_send_ms=0 WHERE ticket_id=%s", (bad,))
    wait(lambda: state(bad) == ("DONE", 3))
    print("PASS three failures, rollback and explicit retry", flush=True)

    # One hot order, with manual review so the reserved quota remains observable.
    import threading
    sql("""INSERT INTO orders(order_id,user_id,status,delivered_at,paid_amount_cents)
           VALUES('hot-order','U-1001','DELIVERED',NOW() - INTERVAL 1 DAY,3000)""")
    sql("""INSERT INTO order_items(order_item_id,order_id,sku_id,product_name,
           unit_price_cents,quantity,paid_amount_cents)
           VALUES('hot-item','hot-order','sku','brush',1500,2,3000)""")
    threads = 100
    start = threading.Barrier(threads, timeout=30)

    def compete(key):
        body = dict(requestId=key, userId="U-1001", orderId="hot-order",
                    orderItemId="hot-item", quantity=1, reasonCode="DAMAGED", reasonDetail="test")
        start.wait()
        response = requests.post(base, json=body, timeout=20)
        return response.status_code, response.json()

    with concurrent.futures.ThreadPoolExecutor(threads) as pool:
        results = list(pool.map(compete, [f"hot-{i}" for i in range(threads)]))
        accepted = [r for status, r in results if status == 201]
        assert len(accepted) == 2
        assert sum(status == 409 and "INSUFFICIENT_REFUND_QUOTA" in str(r)
                   for status, r in results) == threads - 2
        db.begin()
        try:
            sql("SELECT order_id FROM orders WHERE order_id='hot-order' FOR UPDATE")
            replay = list(pool.map(compete, [accepted[0]["requestId"]] * threads))
            assert all(status == 200 and r["idempotentReplay"] and
                       r["ticketId"] == accepted[0]["ticketId"] for status, r in replay)
        finally:
            db.rollback()
    assert sql("SELECT COUNT(*) FROM aftersales_tickets WHERE order_id='hot-order'") == (2,)
    assert sql("SELECT reserved_amount_cents FROM orders WHERE order_id='hot-order'") == (3000,)
    assert sql("SELECT reserved_quantity FROM order_items WHERE order_item_id='hot-item'") == (2,)
    print("PASS 100 competing requests, 2 accepted, 98 quota conflicts, 100 replays during lock", flush=True)

    count = 200
    cur.executemany("""INSERT INTO orders(order_id,user_id,status,delivered_at,paid_amount_cents)
                    VALUES(%s,'U-1001','DELIVERED',NOW() - INTERVAL 1 DAY,1500)""",
                    [(f"load-{i}",) for i in range(count)])
    cur.executemany("""INSERT INTO order_items(order_item_id,order_id,sku_id,product_name,
                    unit_price_cents,quantity,paid_amount_cents) VALUES(%s,%s,'sku','brush',1500,1,1500)""",
                    [(f"item-{i}", f"load-{i}") for i in range(count)])

    def submit(i):
        begin = time.perf_counter()
        create(f"bench-{i}", f"load-{i}", f"item-{i}")
        return (time.perf_counter() - begin) * 1000

    begin = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(20) as executor:
        times = sorted(executor.map(submit, range(count)))
    elapsed = time.perf_counter() - begin
    wait(lambda: sql("""SELECT COUNT(*) FROM orders o JOIN aftersales_tickets t USING(order_id)
                        JOIN refund_outbox r USING(ticket_id)
                        WHERE o.order_id LIKE 'load-%' AND t.status='REFUNDED' AND r.state='DONE'
                        AND o.reserved_amount_cents=0 AND o.refunded_amount_cents=1500""") == (count,))
    result = dict(requests=count, threads=20, workers=4, post_per_sec=round(count / elapsed, 2),
                  p50_ms=round(median(times), 2), p95_ms=round(times[math.ceil(.95 * count)-1], 2),
                  total_seconds=round(time.perf_counter()-begin, 2), refunded=count)
    print(json.dumps(result))
    (LOCAL / "stream-result.json").write_text(json.dumps(result, indent=2), encoding="utf8")


def exercise_diagnosis(http, sql, send):
    import threading
    order = "ORD-20261201-001"
    endpoint = f"http://127.0.0.1:{http}/api/orders/{order}/refund-diagnosis"
    def ask():
        return send("messages", {"text": f"{order} 退款为什么还没到账，还能退多少？"})
    assert ask()["diagnosis"][0]["code"] == "NO_TASK"
    sql("""INSERT INTO refund_outbox(ticket_id, state, failures)
           SELECT ticket_id, 'FAILED', 3 FROM aftersales_tickets WHERE order_id=%s""", (order,))
    failed = ask()
    assert failed["diagnosis"][0]["code"] == "FAILED" and "失败 3 次" in failed["reply"]
    assert "剩余可退 ¥185.00" in failed["reply"]
    assert "diagnosis" not in send("messages", {"text": "ORD-20261204-004 退款没到账"})
    denied = requests.get(endpoint, params={"userId": "U-2002"}, timeout=10)
    assert denied.status_code == 404 and "ticketId" not in denied.text
    count = 100
    barrier = threading.Barrier(count, timeout=45)
    def poll(_):
        barrier.wait()
        start = time.perf_counter()
        res = requests.get(endpoint, params={"userId": "U-1001"}, timeout=15)
        res.raise_for_status()
        body = res.json()
        assert body["tickets"][0]["taskState"] == "FAILED"
        return body["readId"], (time.perf_counter()-start)*1000
    with concurrent.futures.ThreadPoolExecutor(count) as pool:
        rows = list(pool.map(poll, range(count)))
    reads = len(set(key for key, _ in rows))
    sql("UPDATE refund_outbox SET state='READY' WHERE state='FAILED'")
    assert ask()["diagnosis"][0]["code"] == "RETRY"
    assert sql("SELECT COUNT(*) FROM aftersales_tickets WHERE order_id=%s", (order,)) == (1,)
    stats = dict(requests=count, reads=reads, merged=count-reads, p95_ms=round(sorted(ms for _,ms in rows)[94],2))
    print("PASS diagnosis, ownership, fresh state", stats, flush=True)
    (LOCAL / "diagnosis-load.json").write_text(json.dumps(stats), encoding="utf8")


if __name__ == "__main__":
    LOCAL.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=LOCAL) as folder, ExitStack() as resources:
        run(resources, Path(folder))
