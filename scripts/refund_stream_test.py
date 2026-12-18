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
               SPRING_PROFILES_ACTIVE="local", REFUND_ASYNC_ENABLED="false" if "--inquiry-only" in sys.argv else "true",
               REFUND_ASYNC_REDIS_URI=f"redis://127.0.0.1:{queue}", REFUND_ASYNC_STREAM=stream,
               REFUND_ASYNC_WORKERS="4", NO_PROXY="localhost,127.0.0.1")
    jar = next((ROOT / "aftersales-service/target").glob("aftersales-service-*.jar"))
    launch("java", [Path(os.environ["JAVA_HOME"]) / "bin" / "java", "-jar", jar], env=env)
    wait(lambda: requests.get(base + "/TKT-20261205-0001", timeout=3).ok, 90)
    sql("UPDATE orders SET delivered_at=NOW() - INTERVAL 1 DAY")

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


if __name__ == "__main__":
    LOCAL.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=LOCAL) as folder, ExitStack() as resources:
        run(resources, Path(folder))
