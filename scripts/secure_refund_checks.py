"""Only used by refund_stream_test.py against its private, disposable services."""
from concurrent.futures import ThreadPoolExecutor
import json
import time
import uuid

import requests


def run_cases(base, url, key, buyer, operator, sql, wait, broker, local, live=False):
    order, other = "ORD-20261201-001", "ORD-20261202-002"
    stats = []

    def post(path, body, auth=None, grant=None, expected=200):
        headers = {}
        if auth:
            headers["Authorization"] = "Bearer " + auth
        if grant:
            headers["X-Refund-Approval"] = grant
        r = requests.post(path, json=body, headers=headers, timeout=90)
        if expected is not None:
            assert r.status_code == expected, (path, r.status_code, r.text[:250])
        return r

    def start(name):
        nonlocal session
        session = url + "/sessions/" + str(uuid.uuid4())
        stats.append(dict(case=name, turns=0, roundtrip_ms=0, calls=0, tokens=0))

    session = None

    def send(text=None, card=None, approval=None, status=200):
        path = "/messages" if text else "/confirm"
        body = {"text":text} if text else {"review_id":card["review_id"], "approval":approval}
        before = time.perf_counter()
        result = post(session + path, body, key, expected=status).json()
        if status != 200:
            return result
        for field in ("calls", "tokens"):
            stats[-1][field] += result["usage"][field]
        stats[-1]["turns"] += 1
        stats[-1]["roundtrip_ms"] += round((time.perf_counter()-before)*1000)
        return result

    def authorize(data):
        return post(base + "/authorizations", data, buyer).json()["approval"]

    def submit(card):
        before = time.perf_counter()
        token = authorize(card["authorization"])
        stats[-1]["roundtrip_ms"] += round((time.perf_counter()-before)*1000)
        response = send(card=card, approval=token)
        assert response["stage"] == "submitted", response["stage"]
        assert response.get("recovery") == "RECOVERED_BY_LOOKUP", response.get("recovery")
        result = sql("SELECT ticket_id FROM aftersales_tickets WHERE request_id=%s",
                     (card["authorization"]["requestId"],))
        assert result
        return result[0]

    start("policy")
    policy = send("退款规则是什么？")
    assert "15 天" in policy["reply"] and "¥100.00" in policy["reply"]
    assert "amount" in {ref["id"] for ref in policy["citations"]}
    if live:
        for i, text in enumerate(("售后入口会在收货后第几天关闭？","退款金额恰好一百也得人工看吗？","还没点确认收货，支持申请退款吗？")):
            start(f"policy_{i}")
            reply = send(text)
            stats[-1]["citations"] = [r["id"] for r in reply.get("citations", [])]
            assert not reply.get("review")
            assert ("window","amount","status")[i] in stats[-1]["citations"], stats[-1]
        for i, text in enumerate(("我下单的时候手一滑点了蓝色", "我要的红款，打开包裹却是蓝款", "打开盒子发现手柄已经断成两截")):
            start(f"reason_{i}")
            reply = send(order+" 杯刷退一件，"+text)
            stats[-1]["reason"] = reply.get("review", {}).get("authorization", {}).get("reasonCode")
            if not reply.get("review"):
                reply = send(("3", "1", "4")[i])
            assert reply["review"]["authorization"]["reasonCode"] == ("DISLIKED", "WRONG_ITEM", "DAMAGED")[i]
            assert send("取消申请")["stage"] == "cancelled"
        print("Live usage", stats)
        assert sum(row["tokens"] for row in stats) > 0
    start("ambiguous")
    for text in (order + " 杯刷退一件，可能是发错了也可能是我买错了", "好像是吧", "我也不确定"):
        answer = send(text)
        assert not answer.get("review"), answer["stage"]
    assert sql("SELECT COUNT(*) FROM aftersales_tickets WHERE order_id=%s", (order,)) == (0,)
    print("PASS ambiguous responses did not authorize a write")

    start("resume_edit_timeout")
    first = send(order+" 杯刷退一件，寄错了")["review"]
    query = send("查询 "+other+" 的退款记录")
    assert other in query["reply"] and not query.get("review")
    resumed = send("继续申请")["review"]
    assert resumed["authorization"]["checkpointId"] != first["authorization"]["checkpointId"]
    card = send("改成两件")["review"]
    data = card["authorization"]
    assert data["requestId"] != first["authorization"]["requestId"] and data["amountCents"] == 3000
    send(card=resumed, status=409)
    send(card=card, status=403)
    body = dict(data, userId="U-1001", reasonDetail="test")

    permit = base+"/authorizations"
    post(permit, data, key, expected=403)
    post(permit, data, operator, expected=403)
    post(base, body, expected=403)
    wrong = authorize(dict(data, amountCents=1))
    post(base, body, grant=wrong, expected=409)
    expired = authorize(data)
    sql("UPDATE refund_approval SET expires_ms=0 WHERE request_id=%s", (data["requestId"],))
    post(base, body, grant=expired, expected=409)
    token = authorize(data)
    for change in (dict(sessionId="other"),dict(checkpointId="other"),dict(amountCents=1),dict(quantity=1), dict(userId="U-2002"), dict(reasonCode="DAMAGED"),
                   dict(orderItemId="ITEM-001-A"), dict(orderId=other), dict(requestId="other")):
        post(base, dict(body, **change), grant=token, expected=409)
    assert sql("SELECT COUNT(*) FROM aftersales_tickets WHERE order_id=%s", (order,)) == (0,)
    print("PASS independent credential, missing/expired grant, amount and field tampering")
    sql("""CREATE TRIGGER block_accounting BEFORE UPDATE ON aftersales_tickets FOR EACH ROW
           SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='accounting offline'""")
    ticket = submit(card)
    send(card=card, status=409)
    post(base, body, grant=token, expected=409)
    state = "SELECT status, retry_count FROM refund_outbox WHERE biz_id=%s"
    wait(lambda: sql(state,(ticket,)) == ("DEAD",3))
    sql("DROP TRIGGER block_accounting")
    print("PASS post-commit timeout recovered once and three accounting failures")
    cancel_url = base+"/"+ticket+"/cancel-failed"
    reason = {"reason":"verified no payment"}
    post(cancel_url, reason, buyer, expected=403)
    balance = """SELECT o.reserved_amount_cents,i.reserved_amount_cents,i.reserved_quantity,
                        o.refunded_amount_cents FROM orders o JOIN order_items i ON i.order_id=o.order_id
                        WHERE i.order_item_id='ITEM-001-C'"""
    assert sql(balance) == (3000,3000,2,0)
    sql("""CREATE TRIGGER block_audit BEFORE INSERT ON refund_cancellation FOR EACH ROW
           SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='audit offline'""")
    post(cancel_url, reason, operator, expected=500)
    assert sql(balance) == (3000,3000,2,0) and sql(state,(ticket,)) == ("DEAD",3)
    sql("DROP TRIGGER block_audit")
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda _:post(cancel_url, reason, operator, expected=None).status_code, range(8)))
    assert sorted(codes) == [200]+[409]*7, codes
    assert sql("SELECT operator_id,amount,quantity,failures,reason FROM refund_cancellation WHERE ticket_id=%s",
               (ticket,)) == ("staff-01",3000,2,3,reason["reason"])
    broker.publish(ticket, 3)
    wait(lambda: broker.status().message_count == 0)
    assert sql(state,(ticket,)) == ("CANCELLED",3) and sql(balance)==(0,0,0,0)
    start("cancelled_diagnosis")
    report = send(order+" 退款没到账，怎么回事？")
    assert report["diagnosis"][0]["code"] == "CANCELLED", report["stage"]
    print("PASS audit rollback, 8 cancellations, one release, stale delivery and Agent diagnosis")

    start("quota_changed")
    draft = send(order+" 杯刷退两件，寄错了")["review"]
    send("查询 "+other+" 的退款记录")
    paused_session = session
    start("competing")
    rival = send(order+" 杯刷退一件，寄错了")["review"]["authorization"]
    rival_body = dict(rival, userId="U-1001")
    rival_grant = authorize(rival)
    sql("""CREATE TRIGGER block_insert BEFORE INSERT ON aftersales_tickets FOR EACH ROW
           SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='insert unavailable'""")
    post(base, rival_body, grant=rival_grant, expected=500)
    sql("DROP TRIGGER block_insert")
    used = "SELECT used_ms FROM refund_approval WHERE request_id=%s"
    assert sql(used, (rival["requestId"],)) == (None,)
    assert sql(balance) == (0,0,0,0)
    with ThreadPoolExecutor(2) as pool:
        replies = list(pool.map(lambda _: post(base, rival_body, grant=rival_grant, expected=None), range(2)))
    assert sorted(r.status_code for r in replies) == [201,409]
    assert sql(used, (rival["requestId"],))[0] is not None
    created = next(r.json() for r in replies if r.status_code == 201)
    wait(lambda: sql(state,(created["ticketId"],)) == ("DONE",0))
    post(base, rival_body, grant=rival_grant, expected=409)
    session = paused_session
    post(base+"/"+created["ticketId"]+"/cancel-failed", reason, operator, expected=409)
    result = send("继续申请")
    assert not result.get("review") and "1 件" in result["reply"], result["stage"]
    assert sql(balance) == (0,0,0,1500)
    print("PASS concurrent authorization and reduced quota while paused")
    start("normal_after_cancel")
    final = send(order+" 杯刷退一件，寄错了")["review"]
    completed = submit(final)
    wait(lambda: sql(state,(completed,)) == ("DONE",0))
    assert sql(balance) == (0,0,0,3000)
    assert sql("SELECT COUNT(*) FROM aftersales_tickets WHERE order_id=%s", (order,)) == (3,)
    print("PASS reapplication after cancellation", stats)
    post(permit, data, buyer, expected=409)
    with ThreadPoolExecutor(24) as pool:
        codes = list(pool.map(lambda i: post(permit, dict(data, requestId=f"limit-{i}"), buyer, expected=None).status_code, range(60)))
    assert set(codes) == {200,429}, codes
    print("PASS AOP rate limit")
    (local/"secure-result.json").write_text(json.dumps(stats,indent=2),encoding="utf8")
