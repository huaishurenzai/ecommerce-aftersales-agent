"""Run against private, disposable MySQL 8, RabbitMQ and Redis processes on loopback."""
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
        prefix = next((flag[2:]+"-" for flag in ("--pytest","--bench","--cas","--migration","--ack-crash","--offline","--boost","--secure") if flag in sys.argv), "stream-")
        log = stack.enter_context((LOCAL / (prefix + name + ".log")).open("wb"))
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
    url = f"jdbc:mysql://127.0.0.1:{sql_port}/refund_test?useSSL=false&serverTimezone=Asia/Shanghai"
    env = dict(os.environ, REFUND_APPROVAL_REQUIRED="false", AFTERSALES_PORT=str(http), AFTERSALES_DB_URL=url,
               AFTERSALES_DB_USER="root", AFTERSALES_DB_PASSWORD=password,
               SPRING_PROFILES_ACTIVE="local",
               REFUND_ASYNC_ENABLED="false" if {"--inquiry-only", "--review-only","--pytest"}.intersection(sys.argv) else "true",
               REFUND_ASYNC_REDIS_URI=f"redis://127.0.0.1:{queue}", SPRING_RABBITMQ_PORT=str(port()),
               REFUND_ASYNC_WORKERS="4", NO_PROXY="localhost,127.0.0.1")
    secure = "--secure" in sys.argv
    buyer_key, operator_key = secrets.token_hex(32), secrets.token_hex(32)
    if secure or "--review-only" in sys.argv:
        env.update(REFUND_APPROVAL_REQUIRED="true", REFUND_APPROVAL_USERS="U-1001:"+buyer_key,
                   REFUND_APPROVAL_OPERATORS="staff-01:"+operator_key)
    if "--cas" in sys.argv:
        env.update(REFUND_CAS="true", REFUND_TRAFFIC_ENABLED="true", REFUND_TRAFFIC_LIMIT="300")
    if "--bench" in sys.argv:
        env.update(REFUND_TRAFFIC_ENABLED="true",REFUND_TRAFFIC_LIMIT="300")
    if secure:
        env.update(REFUND_ASYNC_ENABLED="true", AFTERSALES_DEMO_POST_COMMIT_DELAY_MS="2200")
    jar = next((ROOT / "aftersales-service/target").glob("aftersales-service-*.jar"))
    isolated_jar = shutil.copy2(jar, tmp / "service.jar")
    java_args = [Path(os.environ["JAVA_HOME"]) / "bin" / "java", "-jar", isolated_jar]
    if "--migration" in sys.argv:
        previous = subprocess.check_output(["git","show","6aa953f:scripts/init-db/01-schema.sql"],
                                           cwd=ROOT, text=True,encoding="utf8")
        def execute_script(text):
            for statement in text.split(";"):
                if statement.strip():
                    cur.execute(statement)
        execute_script(previous)
        sql("INSERT INTO refund_outbox VALUES('one','READY',1,1000),('two','FAILED',3,0),('three','DONE',0,0)")
        for script in ("refund-approval.sql","refund-ha.sql"):
            execute_script((ROOT/"scripts/migrations"/script).read_text(encoding="utf8"))
        cur.execute("SELECT biz_id,status,retry_count,next_retry_time FROM refund_outbox ORDER BY id")
        assert sorted(cur.fetchall())==[("one","PENDING",1,1000),("three","DONE",0,0),("two","DEAD",3,0)]
        assert sql("SELECT COUNT(*) FROM refund_outbox WHERE JSON_UNQUOTE(JSON_EXTRACT(payload,'$.ticket'))=biz_id")== (3,)
        print("PASS existing outbox migration")
        return
    if "--mysql-bench" in sys.argv:
        from benchmark_mysql import benchmark
        for statement in (ROOT/"scripts/init-db/01-schema.sql").read_text(encoding="utf8").split(";"):
            if statement.strip():
                cur.execute(statement)
        benchmark(cur)
        return
    if {"--boost","--pytest","--review-only","--bench","--cas"}.intersection(sys.argv) or secure:
        env.update(REFUND_TRAFFIC_ENABLED="true", REFUND_TRAFFIC_LIMIT="2" if "--boost" in sys.argv else env.get("REFUND_TRAFFIC_LIMIT","30"))
        server = os.environ.get("REDIS_SERVER") or shutil.which("redis-server")
        launch("redis", [server, "--bind", "127.0.0.1", "--port", str(queue), "--save", "",
                         "--appendonly", "no"])
        client = redis.Redis(host="127.0.0.1", port=queue, decode_responses=True)
        wait(client.ping)
        stack.callback(client.close)
    if env["REFUND_ASYNC_ENABLED"] == "true" and "--offline" not in sys.argv:
        from refund_broker import start_broker
        broker = start_broker(stack, tmp, launch, port, env)
    if "--ack-crash" in sys.argv:
        from refund_ack_test import start_ack_hold
        proxy, held, release = start_ack_hold(stack, int(env["SPRING_RABBITMQ_PORT"]))
        worker = launch("java", java_args, env=dict(env, SPRING_RABBITMQ_PORT=str(proxy)))
    else:
        launch("java", java_args, env=env)
    wait(lambda: requests.get(base + "/TKT-20261205-0001", timeout=3).ok, 90)
    sql("UPDATE orders SET delivered_at=NOW() - INTERVAL 1 DAY")

    if "--cas" in sys.argv:
        from benchmark_java import cas_check
        cas_check(cur,base)
        return
    if "--bench" in sys.argv:
        from benchmark_java import benchmark
        benchmark(cur,base,wait,client)
        return
    if "--pytest" in sys.argv:
        env.update(REFUND_REDIS_URL=f"redis://127.0.0.1:{queue}", PYTHONWARNINGS="ignore",
                   AFTERSALES_JAVA_BASE_URL=f"http://127.0.0.1:{http}", OPENAI_API_KEY="sk-fake-openai-key")
        env.update(PYTHONPATH=os.pathsep.join([str(ROOT/"agent-service-toolkit/src"),str(ROOT/"evals"),
                                               str(LOCAL/"agent-test-deps"),str(LOCAL/"async-libs")]))
        endpoint = port()
        env.update(AGENT_URL=f"http://127.0.0.1:{endpoint}",
                   LANGSMITH_TRACING="false", LANGCHAIN_TRACING_V2="false", OPENBLAS_NUM_THREADS="1")
        test_service = launch("toolkit", [sys.executable,"-m","uvicorn","service:app",
                              "--host","127.0.0.1","--port",str(endpoint)],env=dict(env,USE_FAKE_MODEL="true",DEFAULT_MODEL="fake"))
        def toolkit_ready():
            if test_service.poll() is not None:
                raise RuntimeError("See .local/pytest-toolkit.log")
            return requests.get(env["AGENT_URL"]+"/info",timeout=5).ok
        wait(toolkit_ready,240)
        subprocess.run([sys.executable,"-m","pytest","-q","--asyncio-mode=auto","--tb=short","--run-docker",
                        "-c","agent-service-toolkit/pyproject.toml","evals","agent-service-toolkit/tests"],
                       cwd=ROOT,env=env,check=True)
        return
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
        check(connect, sql, base, peer, client, wait)
        return
    if "--review-only" in sys.argv or secure:
        import uuid
        api_port = port()
        key = secrets.token_hex(32)
        home = ROOT / "agent-service-toolkit"
        python = home / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        api_env = dict(os.environ, REFUND_PORT=str(api_port), REFUND_HOST="127.0.0.1",
                       REFUND_ACCOUNTS=json.dumps({"U-1001": key}), REFUND_REDIS_URL=f"redis://127.0.0.1:{queue}",
                       AFTERSALES_JAVA_BASE_URL=f"http://127.0.0.1:{http}",
                       COMPATIBLE_MODEL="offline", COMPATIBLE_BASE_URL="http://127.0.0.1:1/v1",
                       COMPATIBLE_API_KEY="offline", NO_PROXY="localhost,127.0.0.1")
        if secure:
            api_env.update(AFTERSALES_HTTP_TIMEOUT_SECONDS="1.5")
        for name in ("REFUND_APPROVAL_USERS", "REFUND_APPROVAL_OPERATORS", "MYSQL_PASSWORD"):
            api_env.pop(name, None)
        api_env.update(LANGCHAIN_TRACING_V2="false", LANGSMITH_TRACING="false")
        if "--live" in sys.argv:
            api_env["REFUND_MODEL"] = "openai-compatible"
            from dotenv import dotenv_values
            settings = dotenv_values(home / ".env")
            if (settings["COMPATIBLE_MODEL"] != "glm-4-flash" or
                    settings["COMPATIBLE_BASE_URL"].rstrip("/") != "https://open.bigmodel.cn/api/paas/v4"):
                raise ValueError("Expected Zhipu glm-4-flash")
            for name in ("COMPATIBLE_BASE_URL", "COMPATIBLE_MODEL", "COMPATIBLE_API_KEY"):
                api_env[name] = settings[name]
        api = launch("review", [python, home / "src/run_refund_api.py"], env=api_env)
        url = f"http://127.0.0.1:{api_port}"
        def ready():
            if api.poll() is not None:
                raise RuntimeError("Check the review service log in .local")
            return requests.get(url + "/ready", timeout=5).status_code == 204
        wait(ready, 240)
        session = url + "/sessions/" + str(uuid.uuid4())
        def send(action, data, expected=200):
            res = requests.post(session + "/" + action, json=data, timeout=120,
                                headers={"Authorization": "Bearer " + key})
            assert res.status_code == expected, (res.status_code, res.text)
            return res.json()
        if secure:
            from secure_refund_checks import run_cases
            run_cases(base, url, key, buyer_key, operator_key, sql, wait, broker, LOCAL, live="--live" in sys.argv)
            return
        policy = send("messages", {"text": "退款规则是什么？"})
        assert "15 天" in policy["reply"] and "¥100.00" in policy["reply"], policy
        assert "amount" in {ref["id"] for ref in policy["citations"]}
        print("PASS API policy citations and Java thresholds")
        old = send("messages", {"text": "ORD-20261201-001 杯刷退一件，寄错了"})["review"]
        send("messages", {"text":"查询 ORD-20261202-002 的退款记录"})
        stop(api)
        api = launch("review-restart", [python, home / "src/run_refund_api.py"], env=api_env)
        wait(ready,240)
        restored = send("messages", {"text":"继续申请"})["review"]
        assert restored["authorization"]["requestId"] == old["authorization"]["requestId"]
        print("PASS process restart and draft recovery")
        new = send("messages", {"text": "改成两件"})["review"]
        assert (old["amount_cents"], new["amount_cents"]) == (1500, 3000)
        assert new["changes"] == {"quantity": {"from": 1, "to": 2},
                                  "amount_cents": {"from": 1500, "to": 3000}}
        send("confirm", {"review_id": old["review_id"]}, 409)
        assert sql("SELECT COUNT(*) FROM aftersales_tickets WHERE order_id='ORD-20261201-001'") == (0,)
        authorization = requests.post(base+"/authorizations", json=new["authorization"],
                                      headers={"Authorization": "Bearer "+buyer_key}, timeout=10)
        authorization.raise_for_status()
        result = send("confirm", {"review_id": new["review_id"], "approval": authorization.json()["approval"]})
        assert result["stage"] == "submitted"
        send("confirm", {"review_id": new["review_id"]}, 409)
        assert sql("""SELECT COUNT(*),SUM(refund_amount_cents) FROM aftersales_tickets
                      WHERE order_id='ORD-20261201-001'""") == (1, 3000)
        assert result["trace_id"] in (LOCAL / "stream-java.log").read_text(encoding="utf8", errors="replace")
        exercise_diagnosis(http, sql, send)
        print("PASS HTTP, Redis, stdio MCP, Java, MySQL, stale/replayed 409, one 3000-cent ticket, trace")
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
        return sql("SELECT status, retry_count FROM refund_outbox WHERE biz_id=%s", (ticket,))

    if "--ack-crash" in sys.argv:
        sql("CREATE TABLE refund_changes (amount BIGINT NOT NULL)")
        sql("""CREATE TRIGGER audit_refund AFTER UPDATE ON orders FOR EACH ROW
               INSERT INTO refund_changes(amount) VALUES (NEW.refunded_amount_cents-OLD.refunded_amount_cents)""")
        ticket = create("post-commit-crash")
        assert held.wait(45), "Basic.Ack not observed"

        def check_balance():
            assert state(ticket) == ("DONE", 0)
            assert sql("SELECT status FROM aftersales_tickets WHERE ticket_id=%s", (ticket,)) == ("REFUNDED",)
            assert sql("SELECT reserved_amount_cents,refunded_amount_cents FROM orders WHERE order_id='ORD-20261201-001'") == (0, 1500)
            assert sql("SELECT COUNT(*),SUM(amount) FROM refund_changes WHERE amount<>0") == (1, 1500)

        check_balance()
        wait(lambda: broker.status().message_count == 0)
        stop(worker)
        release.set()
        wait(lambda: broker.status().message_count == 1)
        launch("java-restarted", java_args, env=env)
        wait(lambda: broker.status().consumer_count > 0 and broker.status().message_count == 0, 100)
        check_balance()
        print("PASS post-commit crash, broker redelivery, one balance change, 1500 cents, DONE")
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
    first = create("first")
    if "--offline" in sys.argv:
        wait(lambda: state(first) == ("DONE", 0))
        assert sql("SELECT refunded_amount_cents FROM orders WHERE order_id='ORD-20261201-001'") == (1500,)
        print("PASS MySQL accounting during RabbitMQ outage")
        return
    wait(lambda: broker.status().consumer_count == 4)
    manual = create("manual", item="ITEM-001-B")
    if state(manual) != ("DONE", 0):
        response = requests.post(base + f"/{manual}/simulate-refund", json={}, timeout=20)
        assert response.status_code in (200,409)
    pending = create("review", item="ITEM-001-A", reason="DAMAGED")
    assert state(pending) is None
    post(f"/{pending}/review", dict(decision="APPROVE", reviewer="test"))
    rejected = create("reject", item="ITEM-001-A", reason="DAMAGED")
    post(f"/{rejected}/review", dict(decision="REJECT", reviewer="test"))
    assert state(rejected) is None
    wait(lambda: state(first) == state(manual) == state(pending) == ("DONE", 0))
    for _ in range(16):
        broker.publish(first, 0)
    broker.channel.basic_publish("", broker.queue, b"invalid", mandatory=True)
    wait(lambda: broker.status(".invalid").message_count == 1)
    wait(lambda: broker.status().message_count == 0)
    assert sql("SELECT reserved_amount_cents,refunded_amount_cents FROM orders WHERE order_id='ORD-20261201-001'") == (0, 14000)
    print("PASS invalid message isolated, 16 duplicates, no double refund", flush=True)

    # A trigger simulates a persistent write failure only in this disposable database.
    sql("""CREATE TRIGGER reject_refund BEFORE UPDATE ON aftersales_tickets FOR EACH ROW
           SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='refund unavailable'""")
    bad = create("retry")
    wait(lambda: state(bad) == ("DEAD", 3))
    assert sql("SELECT status FROM aftersales_tickets WHERE ticket_id=%s", (bad,)) == ("APPROVED",)
    assert sql("SELECT reserved_amount_cents FROM orders WHERE order_id='ORD-20261201-001'") == (1500,)
    sql("DROP TRIGGER reject_refund")
    sql("UPDATE refund_outbox SET status='PENDING',next_retry_time=0 WHERE biz_id=%s", (bad,))
    wait(lambda: state(bad) == ("DONE", 3))
    print("PASS three failures, rollback and explicit retry", flush=True)

    sql("""INSERT INTO orders(order_id,user_id,status,delivered_at,paid_amount_cents)
           VALUES('retry-order','U-1001','DELIVERED',NOW() - INTERVAL 1 DAY,1500)""")
    sql("""INSERT INTO order_items(order_item_id,order_id,sku_id,product_name,
           unit_price_cents,quantity,paid_amount_cents)
           VALUES('retry-item','retry-order','sku','brush',1500,1,1500)""")
    sql("""CREATE TRIGGER transient_lock BEFORE UPDATE ON aftersales_tickets FOR EACH ROW
           SIGNAL SQLSTATE '40001' SET MYSQL_ERRNO=1213, MESSAGE_TEXT='retry transaction'""")
    transient = create("transient", "retry-order", "retry-item")
    wait(lambda: state(transient) == ("PENDING", 3))
    sql("DROP TRIGGER transient_lock")
    wait(lambda: state(transient) == ("DONE", 3))
    assert sql("SELECT reserved_amount_cents,refunded_amount_cents FROM orders WHERE order_id='retry-order'") == (0,1500)
    print("PASS automatic recovery after three transient failures", flush=True)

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
                        JOIN refund_outbox r ON r.biz_id=t.ticket_id
                        WHERE o.order_id LIKE 'load-%' AND t.status='REFUNDED' AND r.status='DONE'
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
    sql("""INSERT INTO refund_outbox(biz_id, status, retry_count,payload)
           SELECT ticket_id, 'DEAD', 3, JSON_OBJECT('ticket',ticket_id) FROM aftersales_tickets WHERE order_id=%s""", (order,))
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
    sql("UPDATE refund_outbox SET status='PENDING' WHERE status='DEAD'")
    assert ask()["diagnosis"][0]["code"] == "RETRY"
    assert sql("SELECT COUNT(*) FROM aftersales_tickets WHERE order_id=%s", (order,)) == (1,)
    stats = dict(requests=count, reads=reads, merged=count-reads, p95_ms=round(sorted(ms for _,ms in rows)[94],2))
    print("PASS diagnosis, ownership, fresh state", stats, flush=True)
    (LOCAL / "diagnosis-load.json").write_text(json.dumps(stats), encoding="utf8")


if __name__ == "__main__":
    LOCAL.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=LOCAL) as folder, ExitStack() as resources:
        run(resources, Path(folder))
