from uuid import uuid4

import httpx
import pytest
from streamlit.testing.v1 import AppTest

from refund_portal import PortalError, RefundSession, Review, Turn

ACCOUNT = "a" * 36
BUYER = "b" * 36
ORDER = "ORD-20261201-001"
PROMPT = f"{ORDER} 杯刷退一件，寄错了"
APPROVAL = str(uuid4())


def card(session, *, quantity=1, action="submit"):
    auth = dict(
        requestId=f"req-{quantity}", orderId=ORDER, orderItemId="ITEM-001-C",
        quantity=quantity, amountCents=1500 * quantity, reasonCode="WRONG_ITEM",
        sessionId=str(session), checkpointId=str(uuid4()),
    )
    return dict(
        action=action, authorization=auth, review_id=uuid4().hex, expires_in=300, order=ORDER,
        item=auth["orderItemId"], product="杯刷", quantity=quantity, amount_cents=auth["amountCents"],
        reason="寄错商品", manual_review=False,
    )


@pytest.fixture
def requests(monkeypatch):
    calls = []
    monkeypatch.setenv("AFTERSALES_JAVA_BASE_URL", "http://orders.test")
    monkeypatch.setenv("REFUND_API_URL", "http://assistant.test")

    def reply(method, url, *, headers, json, **options):
        assert options["follow_redirects"] is False and options["trust_env"] is False
        calls.append((method, url, headers["Authorization"], json))
        if url == "http://orders.test/api/tickets/authorizations":
            if headers["Authorization"] != f"Bearer {BUYER}":
                return httpx.Response(403, text="secret server detail")
            return httpx.Response(200, json={"approval": APPROVAL})
        assert url.startswith("http://assistant.test/")
        assert headers["Authorization"] == f"Bearer {ACCOUNT}"
        if url.endswith("/orders"):
            assert method == "GET" and not json
            return httpx.Response(200, json={
                "user_id": "U-1001", "orders": [{"order": ORDER, "products": ["杯刷"]}],
            })
        if url.endswith("/messages"):
            if json["text"] == "确认":
                return httpx.Response(409, headers={"X-Refund-Decision": "separate_confirmation_required"})
            if json["text"] == "取消申请":
                return httpx.Response(200, json={"reply": "已取消", "stage": "cancelled"})
            review = card(url.split("/")[-2], quantity=2 if "两件" in json["text"] else 1)
            return httpx.Response(200, json={"stage": "confirming", "review": review, "reply": ""})
        assert url.endswith("/confirm")
        return httpx.Response(200, json={
            "stage": "submitted", "reply": "", "ticket": {
                "order": ORDER, "id": "TKT-1000", "product": "杯刷", "quantity": 2,
                "reason": "寄错商品", "amount_cents": 3000, "status": "APPROVED",
            },
        })

    monkeypatch.setattr(httpx, "request", reply)
    return calls


def start():
    app = AppTest.from_file("../../src/streamlit_app.py", default_timeout=30)
    app.query_params.update({"user_id": "U-2002", "agent": "chatbot", "model": "test"})
    app.run()
    assert not app.exception and not app.selectbox and not app.sidebar.button
    assert app.text_input[0].label == "账号访问密钥"
    app.text_input[0].input(ACCOUNT)
    click(app, "登录并查看订单")
    assert app.session_state.page.account.profile.user_id == "U-1001"
    return app


def click(app, label):
    next(b for b in app.button if b.label == label).click().run()
    assert not app.exception


def test_authorized_application(requests):
    app = start()
    app.chat_input[0].set_value(PROMPT).run()
    assert app.text_input[0].label == "买家交易密钥"
    first = app.session_state.page.review
    assert first.amount_cents == 1500
    app.chat_input[0].set_value("确认").run()
    assert app.session_state.page.review.review_id == first.review_id
    assert "确认按钮" in app.warning[0].value
    app.chat_input[0].set_value("改成两件").run()
    review = app.session_state.page.review
    assert review.amount_cents == 3000 and review.review_id != first.review_id
    assert all(not call[1].endswith(("/authorizations", "/confirm")) for call in requests)

    app.text_input[0].input(BUYER)
    click(app, "确认提交退款申请")
    assert requests[-2] == (
        "POST", "http://orders.test/api/tickets/authorizations", f"Bearer {BUYER}",
        review.authorization.model_dump(mode="json"),
    )
    assert requests[-1][3] == {"review_id": review.review_id, "approval": APPROVAL}
    assert requests[-1][1].endswith("/confirm")
    assert not app.text_input and app.session_state.page.review is None
    assert "等待退款" in app.session_state.page.history[-1][1]
    assert not any(secret in repr(app.session_state.page) for secret in (BUYER, APPROVAL, ACCOUNT))
    app.run()
    assert sum(call[1].endswith("/confirm") for call in requests) == 1
    click(app, "退出登录")
    assert not app.session_state.page.history and app.session_state.page.account is None


def test_secrets_are_never_messages(requests):
    app = AppTest.from_file("../../src/streamlit_app.py", default_timeout=30).run()
    app.chat_input[0].set_value(BUYER).run()
    assert not app.session_state.page.pending and not requests
    app = start()
    app.chat_input[0].set_value(PROMPT).run()
    count = len(requests)
    for secret in (BUYER, ACCOUNT, "123456"):
        app.chat_input[0].set_value(secret).run()
        assert "请勿" in app.warning[0].value and secret not in repr(app.session_state.page.history)
    for secret in ("", ACCOUNT, "123456"):
        app.text_input[0].input(secret)
        click(app, "确认提交退款申请")
        assert "独立" in app.warning[0].value
    assert len(requests) == count
    app.text_input[0].input("c" * 36)
    click(app, "确认提交退款申请")
    assert "交易密钥无效" in app.warning[0].value and "secret" not in app.warning[0].value
    assert len(requests) == count + 1 and requests[-1][1].endswith("/authorizations")
    click(app, "取消申请")
    assert not app.text_input and app.session_state.page.review is None


def test_expiry_and_conflict_require_a_new_review(requests, monkeypatch):
    app = start()
    app.chat_input[0].set_value(PROMPT).run()
    app.session_state.page.expires = 0
    app.text_input[0].input(BUYER)
    click(app, "确认提交退款申请")
    assert requests[-1][1].endswith("/messages")
    assert app.session_state.page.review is None
    click(app, "重新核对申请")
    original = httpx.request

    def stale(method, url, **options):
        if url.endswith("/confirm"):
            return httpx.Response(409)
        return original(method, url, **options)

    monkeypatch.setattr(httpx, "request", stale)
    app.text_input[0].input(BUYER)
    click(app, "确认提交退款申请")
    assert app.session_state.page.review is None and not app.text_input
    assert "重新核对" in app.warning[0].value


def test_recovery_and_invalid_reviews(requests):
    session = RefundSession.login(ACCOUNT)
    review = Review(**card(session.session_id, action="recover"))
    session.confirm(review)
    assert len(requests) == 2
    assert requests[-1][3] == {"review_id": review.review_id}
    assert requests[-1][1].endswith("/confirm")
    with pytest.raises(PortalError):
        session.confirm(Review(**card(uuid4())), BUYER)
    for field in ("amount_cents", "order", "quantity", "item"):
        data = card(session.session_id)
        data[field] = 3 if isinstance(data[field], int) else "other"
        with pytest.raises(ValueError):
            Turn(review=data, stage="confirming", reply="")
    assert len(requests) == 2
