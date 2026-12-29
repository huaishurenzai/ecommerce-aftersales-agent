"""Read-only refund investigation using a consistent order and task snapshot."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agents.aftersales_agent.mcp_client import _resolve_mcp_client, classify_tool_outcome


class Ticket(BaseModel):
    model_config = ConfigDict(strict=True)
    ticketId: str = Field(pattern=r"^TKT-[a-zA-Z0-9-]{1,60}$")
    status: Literal["PENDING_REVIEW", "REJECTED", "APPROVED", "REFUNDED", "CANCELLED"]
    refundAmountCents: int = Field(gt=0)
    reviewReason: str | None = None
    taskState: Literal["READY", "FAILED", "DONE", "CANCELLED"] | None = None
    failures: int = Field(ge=0)


class Snapshot(BaseModel):
    model_config = ConfigDict(strict=True)
    userId: str
    orderId: str
    paidAmountCents: int = Field(ge=0)
    refundedAmountCents: int = Field(ge=0)
    reservedAmountCents: int = Field(ge=0)
    tickets: list[Ticket]


async def fetch_snapshot(order_id, user_id, *, trace_id, config):
    res = await _resolve_mcp_client(config).call_tool("get_refund_diagnosis", {
        "order_id": order_id, "user_id": user_id, "trace_id": trace_id,
    })
    outcome = classify_tool_outcome(res)
    if outcome != "OK":
        return {"ok": False, "outcome": outcome}
    try:
        snap = Snapshot.model_validate(res.get("data"))
    except ValidationError:
        return {"ok": False, "outcome": "INVALID_RESPONSE"}
    if (snap.userId, snap.orderId) != (user_id, order_id):
        return {"ok": False, "outcome": "OWNERSHIP_MISMATCH"}
    return {"ok": True, "outcome": "OK", "snapshot": snap}


REASONS = {"R1_HIGH_AMOUNT": "申请金额超过自动审核上限",
           "R2_SENSITIVE_REASON": "商品破损或质量问题需要人工审核",
           "R3_EXTENDED_WINDOW": "签收时间超过自动审核期限"}


def explain(t):
    if t.status == "PENDING_REVIEW" and not t.taskState:
        reasons = [REASONS[r] for r in (t.reviewReason or "").split(",") if r in REASONS]
        detail = "、".join(reasons) or "申请正在等待人工审核"
        return "REVIEW", f"{detail}。金额已预占，请等待审核结果。"
    if t.status == "CANCELLED" and t.taskState == "CANCELLED":
        return "CANCELLED", "失败的退款已由人工取消，预占金额和件数已释放。"
    if t.status == "REJECTED" and not t.taskState:
        return "REJECTED", "审核未通过，预占已释放。请联系售后核实拒绝原因。"
    if t.status == "REFUNDED" and t.taskState in (None, "DONE"):
        return "RECORDED", "系统已完成退款记账。若仍未到账，请凭工单号联系售后核对支付渠道流水。"
    if t.status == "APPROVED":
        if t.taskState == "FAILED":
            return "FAILED", f"审核已通过，退款任务失败 {t.failures} 次，已停止自动处理。请凭工单号联系人工处理，勿重复申请。"
        if t.taskState == "READY":
            if t.failures:
                return "RETRY", f"审核已通过，执行失败 {t.failures} 次，等待系统重试。请稍后再查。"
            return "QUEUED", "审核已通过，退款任务等待处理。请稍后再查。"
        if not t.taskState:
            return "NO_TASK", "审核已通过，未查到自动退款任务。请联系售后核实处理方式。"
    return "INCONSISTENT", "工单和退款任务状态不一致，请联系人工复核。"


def investigate(snap):
    tickets = snap.tickets
    refunded = sum(t.refundAmountCents for t in tickets if t.status == "REFUNDED")
    reserved = sum(t.refundAmountCents for t in tickets if t.status in ("APPROVED", "PENDING_REVIEW"))
    if (len({t.ticketId for t in tickets}) != len(tickets)
            or (refunded, reserved) != (snap.refundedAmountCents, snap.reservedAmountCents)
            or refunded + reserved > snap.paidAmountCents):
        return [{"code": "MISMATCH", "message": "订单与工单金额无法核对，请联系人工复核，勿重复提交。"}]
    if not tickets:
        return [{"code": "NO_TICKET", "message": "未查到退款工单。如已提交，请先凭申请单号核实结果。"}]
    rows = []
    for t in tickets:
        code, message = explain(t)
        rows.append(dict(ticket=t.ticketId, code=code, message=message, amount_cents=t.refundAmountCents))
    return sorted(rows, key=lambda r: r["code"] not in ("FAILED", "INCONSISTENT"))
