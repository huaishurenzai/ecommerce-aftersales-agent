"""Client for the buyer's refund page. Credentials have separate destinations."""

import os
import re
from dataclasses import dataclass, field
from typing import Literal, Self
from uuid import UUID, uuid4

import httpx
from pydantic import BaseModel, Field, ValidationError, model_validator

KEY = re.compile(r"[a-zA-Z0-9_-]{32,128}")


class PortalError(Exception):
    """Only user-facing messages cross the UI boundary."""

    def __init__(self, message: str, *, invalidate=False, logout=False):
        super().__init__(message)
        self.invalidate = invalidate
        self.logout = logout


class Order(BaseModel):
    order: str
    products: list[str]


class Account(BaseModel):
    user_id: str
    orders: list[Order]


class Authorization(BaseModel):
    sessionId: UUID
    checkpointId: str
    requestId: str
    orderId: str
    orderItemId: str
    quantity: int = Field(gt=0)
    reasonCode: str
    amountCents: int = Field(gt=0)


class Details(BaseModel):
    order: str
    product: str
    quantity: int
    reason: str
    amount_cents: int


class Review(Details):
    action: Literal["submit", "recover"]
    review_id: str
    item: str
    authorization: Authorization
    expires_in: int
    manual_review: bool | None = None
    changes: dict[str, dict[str, int | str]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def match_authorization(self) -> Self:
        a = self.authorization
        if (self.order, self.item, self.quantity, self.amount_cents) != (
            a.orderId, a.orderItemId, a.quantity, a.amountCents
        ):
            raise ValueError("申请明细与授权内容不一致")
        return self


class Ticket(Details):
    id: str
    status: str


class Turn(BaseModel):
    stage: str
    reply: str
    review: Review | None = None
    ticket: Ticket | None = None
    recovery: str | None = None


class Grant(BaseModel):
    approval: UUID


def _request(path: str, key: str, result_type, body=None, *, transaction=False):
    if transaction:
        base = os.getenv("AFTERSALES_JAVA_BASE_URL", "http://127.0.0.1:8081")
    else:
        base = os.getenv("REFUND_API_URL", "http://127.0.0.1:8091")
    try:
        response = httpx.request(
            "GET" if body is None else "POST",
            base.rstrip("/") + path,
            headers={"Authorization": "Bearer " + key},
            json=body,
            timeout=httpx.Timeout(40, connect=5),
            follow_redirects=False,
            trust_env=False,
        )
        if response.status_code == 200:
            return result_type.model_validate_json(response.content)
        if transaction and response.status_code in (401, 403):
            raise PortalError("交易密钥无效或无权操作这笔订单，请核实后重试。")
        if response.status_code == 401:
            raise PortalError("账号访问密钥无效，请重新登录。", logout=True)
        if response.status_code == 409:
            if response.headers.get("X-Refund-Decision") == "separate_confirmation_required":
                raise PortalError("请在退款明细中核对信息并使用确认按钮提交。")
            raise PortalError("申请已更新或核对时间已过，请重新核对。", invalidate=True)
        if response.status_code == 429:
            raise PortalError("请求过于频繁，请稍后重试。")
        if response.status_code == 403:
            raise PortalError("当前申请未获授权，请重新核对。", invalidate=True)
    except (httpx.HTTPError, httpx.InvalidURL, ValidationError):
        pass
    if transaction:
        raise PortalError("暂时无法完成交易授权，申请尚未提交，请稍后重试。")
    if path.endswith("/confirm"):
        raise PortalError("暂时无法确定提交结果，请先查询退款进度。", invalidate=True)
    raise PortalError("暂时无法连接退款服务，请稍后重试。", invalidate=True)


@dataclass
class RefundSession:
    key: str = field(repr=False)
    profile: Account
    session_id: UUID = field(default_factory=uuid4)

    @classmethod
    def login(cls, key: str) -> Self:
        if not KEY.fullmatch(key):
            raise PortalError("请输入完整的账号访问密钥。")
        return cls(key, _request("/orders", key, Account))

    def new_application(self) -> Self:
        return type(self)(self.key, self.profile)

    @staticmethod
    def check_message(text: str) -> None:
        if KEY.search(text) or re.fullmatch(r"\d{6}", text) or re.search(r"密码\D*\d{6}", text):
            raise PortalError("请勿在对话中发送密钥或密码。请使用专用输入框。")

    def message(self, text: str) -> Turn:
        self.check_message(text)
        path = f"/sessions/{self.session_id}/messages"
        return _request(path, self.key, Turn, {"text": text})

    def confirm(self, review: Review, transaction_key: str = "") -> Turn:
        body = {"review_id": review.review_id}
        if review.authorization.sessionId != self.session_id:
            raise PortalError("当前申请属于另一会话，请重新核对。", invalidate=True)
        if review.action == "submit":
            if not KEY.fullmatch(transaction_key) or transaction_key == self.key:
                raise PortalError("请输入独立的买家交易密钥。")
            grant = _request(
                "/api/tickets/authorizations",
                transaction_key,
                Grant,
                review.authorization.model_dump(mode="json"),
                transaction=True,
            )
            body["approval"] = str(grant.approval)
        return _request(f"/sessions/{self.session_id}/confirm", self.key, Turn, body)
