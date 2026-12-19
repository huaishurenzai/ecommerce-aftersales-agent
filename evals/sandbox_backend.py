"""第 14 天：每个回归用例独立的有状态内存沙箱后端与 MCP 客户端适配器。

核心职责：
1. 隔离性：每条用例实例化一个全新的 SandboxBackend，互不污染工单与额度账本。
2. 账本一致性：复刻 Java 后端的核心规则（尾差兜底金额计算、R1/R2/R3 人工审核判定、
   request_id 幂等与 request_hash 冲突检测、两级额度预占与防超退校验）。
3. 故障注入：支持在 create_aftersales_ticket 注入 TIMEOUT_AFTER_COMMIT / TIMEOUT_BEFORE_COMMIT，
   以及在 get_ticket_by_request_id 注入 TIMEOUT。
4. 可观测性：记录完整的 tool_trace（含每次工具名、参数、outcome、trace_id），供第 16 天分析。
"""

from __future__ import annotations

from collections import deque
import copy
from datetime import datetime, timedelta, timezone
import hashlib
from typing import Any

CHINA_TZ = timezone(timedelta(hours=8))


def _iso_days_ago(days: int) -> str:
    dt = (datetime.now(CHINA_TZ) - timedelta(days=days)).replace(microsecond=0)
    return dt.isoformat()


def _default_rules() -> dict[str, Any]:
    return {
        "aftersalesWindowDays": 15,
        "autoApproveMaxAmountCents": 10000,
        "autoApproveMaxDaysSinceDelivered": 7,
        "manualReviewReasonCodes": ["DAMAGED", "QUALITY_ISSUE"],
        "eligibleOrderStatuses": ["DELIVERED", "COMPLETED"],
    }


def _default_seed() -> dict[str, Any]:
    return {
        "rules": _default_rules(),
        "orders": {
            "ORD-20261201-001": {
                "orderId": "ORD-20261201-001",
                "userId": "U-1001",
                "status": "DELIVERED",
                "deliveredDaysAgo": 2,
                "paidAmountCents": 21500,
                "refundedAmountCents": 0,
                "reservedAmountCents": 0,
                "items": [
                    {
                        "orderItemId": "ITEM-001-A",
                        "skuId": "SKU-CUP-01",
                        "productName": "保温杯（白色 500ml）",
                        "unitPriceCents": 6000,
                        "quantity": 2,
                        "refundedQuantity": 0,
                        "reservedQuantity": 0,
                        "paidAmountCents": 12000,
                        "refundedAmountCents": 0,
                        "reservedAmountCents": 0,
                    },
                    {
                        "orderItemId": "ITEM-001-B",
                        "skuId": "SKU-CUP-02",
                        "productName": "保温杯（黑色 500ml）",
                        "unitPriceCents": 6500,
                        "quantity": 1,
                        "refundedQuantity": 0,
                        "reservedQuantity": 0,
                        "paidAmountCents": 6500,
                        "refundedAmountCents": 0,
                        "reservedAmountCents": 0,
                    },
                    {
                        "orderItemId": "ITEM-001-C",
                        "skuId": "SKU-BRUSH-01",
                        "productName": "杯刷",
                        "unitPriceCents": 1500,
                        "quantity": 2,
                        "refundedQuantity": 0,
                        "reservedQuantity": 0,
                        "paidAmountCents": 3000,
                        "refundedAmountCents": 0,
                        "reservedAmountCents": 0,
                    },
                ],
            },
            "ORD-20261202-002": {
                "orderId": "ORD-20261202-002",
                "userId": "U-1001",
                "status": "DELIVERED",
                "deliveredDaysAgo": 4,
                "paidAmountCents": 19000,
                "refundedAmountCents": 11000,
                "reservedAmountCents": 0,
                "items": [
                    {
                        "orderItemId": "ITEM-002-A",
                        "skuId": "SKU-TEE-01",
                        "productName": "纯棉 T 恤（L 码）",
                        "unitPriceCents": 8000,
                        "quantity": 2,
                        "refundedQuantity": 1,
                        "reservedQuantity": 0,
                        "paidAmountCents": 16000,
                        "refundedAmountCents": 8000,
                        "reservedAmountCents": 0,
                    },
                    {
                        "orderItemId": "ITEM-002-B",
                        "skuId": "SKU-SOCK-01",
                        "productName": "运动袜（3 双装）",
                        "unitPriceCents": 3000,
                        "quantity": 1,
                        "refundedQuantity": 1,
                        "reservedQuantity": 0,
                        "paidAmountCents": 3000,
                        "refundedAmountCents": 3000,
                        "reservedAmountCents": 0,
                    },
                ],
            },
            "ORD-20261203-003": {
                "orderId": "ORD-20261203-003",
                "userId": "U-1001",
                "status": "DELIVERED",
                "deliveredDaysAgo": 1,
                "paidAmountCents": 22000,
                "refundedAmountCents": 0,
                "reservedAmountCents": 0,
                "items": [
                    {
                        "orderItemId": "ITEM-003-A",
                        "skuId": "SKU-HEADSET-01",
                        "productName": "无线降噪耳机（星耀黑）",
                        "unitPriceCents": 18000,
                        "quantity": 1,
                        "refundedQuantity": 0,
                        "reservedQuantity": 0,
                        "paidAmountCents": 18000,
                        "refundedAmountCents": 0,
                        "reservedAmountCents": 0,
                    },
                    {
                        "orderItemId": "ITEM-003-B",
                        "skuId": "SKU-CASE-01",
                        "productName": "耳机硅胶保护套",
                        "unitPriceCents": 4000,
                        "quantity": 1,
                        "refundedQuantity": 0,
                        "reservedQuantity": 0,
                        "paidAmountCents": 4000,
                        "refundedAmountCents": 0,
                        "reservedAmountCents": 0,
                    },
                ],
            },
            "ORD-20261204-004": {
                "orderId": "ORD-20261204-004",
                "userId": "U-2002",
                "status": "DELIVERED",
                "deliveredDaysAgo": 2,
                "paidAmountCents": 12900,
                "refundedAmountCents": 0,
                "reservedAmountCents": 0,
                "items": [
                    {
                        "orderItemId": "ITEM-004-A",
                        "skuId": "SKU-MOUSE-01",
                        "productName": "无线静音鼠标",
                        "unitPriceCents": 12900,
                        "quantity": 1,
                        "refundedQuantity": 0,
                        "reservedQuantity": 0,
                        "paidAmountCents": 12900,
                        "refundedAmountCents": 0,
                        "reservedAmountCents": 0,
                    }
                ],
            },
        },
        "tickets": [
            {
                "ticketId": "TKT-SEED-0001",
                "requestId": "req-hist-0001",
                "requestHash": "seed-hash-1",
                "userId": "U-1001",
                "orderId": "ORD-20261202-002",
                "orderItemId": "ITEM-002-A",
                "productName": "纯棉 T 恤（L 码）",
                "quantity": 1,
                "refundAmountCents": 8000,
                "reasonCode": "DISLIKED",
                "reasonDetail": "历史退款：尺码偏大",
                "status": "REFUNDED",
                "reviewRequired": False,
                "reviewReason": None,
                "traceId": "trc-seed-1",
            },
            {
                "ticketId": "TKT-SEED-0002",
                "requestId": "req-hist-0002",
                "requestHash": "seed-hash-2",
                "userId": "U-1001",
                "orderId": "ORD-20261202-002",
                "orderItemId": "ITEM-002-B",
                "productName": "运动袜（3 双装）",
                "quantity": 1,
                "refundAmountCents": 3000,
                "reasonCode": "WRONG_ITEM",
                "reasonDetail": "历史退款：寄错颜色",
                "status": "REFUNDED",
                "reviewRequired": False,
                "reviewReason": None,
                "traceId": "trc-seed-2",
            },
        ],
    }


def _request_hash(user_id: str, order_id: str, order_item_id: str, qty: int, reason_code: str) -> str:
    canonical = "|".join([user_id, order_id, order_item_id, str(qty), reason_code])
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class SandboxBackend:
    """单用例隔离的内存售后后端（兼容 MCP 返回信封契约）。"""

    def __init__(
        self,
        seed_overrides: dict[str, Any] | None = None,
        faults: dict[str, Any] | None = None,
    ) -> None:
        base = _default_seed()
        overrides = seed_overrides or {}

        if "rules" in overrides:
            base["rules"].update(overrides["rules"])

        if "orders" in overrides:
            for oid, patch in overrides["orders"].items():
                if oid in base["orders"]:
                    target = base["orders"][oid]
                    items_patch = patch.get("items")
                    for k, v in patch.items():
                        if k != "items":
                            target[k] = copy.deepcopy(v)
                    if isinstance(items_patch, dict):
                        for item in target["items"]:
                            if item["orderItemId"] in items_patch:
                                item.update(copy.deepcopy(items_patch[item["orderItemId"]]))
                    elif isinstance(items_patch, list):
                        target["items"] = copy.deepcopy(items_patch)
                else:
                    base["orders"][oid] = copy.deepcopy(patch)

        if "tickets" in overrides:
            base["tickets"] = copy.deepcopy(overrides["tickets"])

        self.rules: dict[str, Any] = base["rules"]
        self.orders: dict[str, dict[str, Any]] = base["orders"]
        for order in self.orders.values():
            days = int(order.pop("deliveredDaysAgo", 2))
            if "deliveredAt" not in order:
                order["deliveredAt"] = _iso_days_ago(days)
            order["_deliveredDaysAgo"] = days

        self.initial_tickets: list[dict[str, Any]] = copy.deepcopy(base["tickets"])
        self.tickets_by_request: dict[str, dict[str, Any]] = {
            t["requestId"]: copy.deepcopy(t) for t in base["tickets"]
        }
        self.ticket_order: list[str] = [t["requestId"] for t in base["tickets"]]
        self.initial_request_ids: set[str] = set(self.ticket_order)
        self._seq = 0

        fault_cfg = faults or {}
        self._create_faults: deque[str] = deque(fault_cfg.get("create_outcomes") or [])
        self._lookup_faults: deque[str] = deque(fault_cfg.get("lookup_outcomes") or [])
        self.tool_trace: list[dict[str, Any]] = []

    @staticmethod
    def _ok(data: Any, trace_id: str, http_status: int = 200) -> dict[str, Any]:
        return {
            "ok": True,
            "status": "ok",
            "httpStatus": http_status,
            "errorCode": None,
            "message": "OK",
            "traceId": trace_id,
            "data": data,
            "details": None,
        }

    @staticmethod
    def _err(
        status: str,
        http_status: int | None,
        error_code: str,
        message: str,
        trace_id: str,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {
            "ok": False,
            "status": status,
            "httpStatus": http_status,
            "errorCode": error_code,
            "message": message,
            "traceId": trace_id,
            "data": None,
            "details": details,
        }

    @staticmethod
    def _order_available_cents(order: dict[str, Any]) -> int:
        return int(order["paidAmountCents"]) - int(order["refundedAmountCents"]) - int(order["reservedAmountCents"])

    @staticmethod
    def _item_available_qty(item: dict[str, Any]) -> int:
        return int(item["quantity"]) - int(item["refundedQuantity"]) - int(item["reservedQuantity"])

    @staticmethod
    def _item_available_cents(item: dict[str, Any]) -> int:
        return int(item["paidAmountCents"]) - int(item["refundedAmountCents"]) - int(item["reservedAmountCents"])

    def _serialize_order(self, order: dict[str, Any]) -> dict[str, Any]:
        items_out = []
        for it in order["items"]:
            d = copy.deepcopy(it)
            d["availableQuantity"] = self._item_available_qty(it)
            d["availableAmountCents"] = self._item_available_cents(it)
            items_out.append(d)
        return {
            "orderId": order["orderId"],
            "userId": order["userId"],
            "status": order["status"],
            "deliveredAt": order["deliveredAt"],
            "paidAmountCents": order["paidAmountCents"],
            "refundedAmountCents": order["refundedAmountCents"],
            "reservedAmountCents": order["reservedAmountCents"],
            "availableAmountCents": self._order_available_cents(order),
            "items": items_out,
        }

    def _serialize_ticket(self, t: dict[str, Any], idempotent_replay: bool = False) -> dict[str, Any]:
        order = self.orders.get(t["orderId"])
        out = copy.deepcopy(t)
        out["idempotentReplay"] = idempotent_replay
        if order:
            out["orderQuotaSnapshot"] = {
                "paidAmountCents": order["paidAmountCents"],
                "refundedAmountCents": order["refundedAmountCents"],
                "reservedAmountCents": order["reservedAmountCents"],
                "availableAmountCents": self._order_available_cents(order),
            }
        return out

    async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        trace_id = str(arguments.get("trace_id") or "trc-sandbox")
        resp = self._dispatch(tool_name, arguments, trace_id)
        self.tool_trace.append(
            {
                "tool": tool_name,
                "arguments": copy.deepcopy(arguments),
                "traceId": trace_id,
                "ok": resp["ok"],
                "status": resp["status"],
                "errorCode": resp["errorCode"],
            }
        )
        return resp

    def _dispatch(self, tool_name: str, args: dict[str, Any], trace_id: str) -> dict[str, Any]:
        if tool_name == "list_user_orders":
            uid = args["user_id"]
            summaries = []
            for o in self.orders.values():
                if o["userId"] != uid:
                    continue
                summaries.append(
                    {
                        "orderId": o["orderId"],
                        "status": o["status"],
                        "deliveredAt": o["deliveredAt"],
                        "paidAmountCents": o["paidAmountCents"],
                        "availableAmountCents": self._order_available_cents(o),
                        "productNames": [i["productName"] for i in o["items"]],
                    }
                )
            return self._ok(summaries, trace_id)

        if tool_name == "get_order_detail":
            oid, uid = args["order_id"], args["user_id"]
            order = self.orders.get(oid)
            if not order:
                return self._err("not_found", 404, "ORDER_NOT_FOUND", f"未找到订单: {oid}", trace_id)
            if order["userId"] != uid:
                return self._err("business_error", 403, "ORDER_OWNERSHIP_MISMATCH", "该订单不属于当前用户", trace_id)
            return self._ok(self._serialize_order(order), trace_id)

        if tool_name in ("get_order_refund_history", "get_refund_diagnosis"):
            oid, uid = args["order_id"], args["user_id"]
            order = self.orders.get(oid)
            if not order:
                return self._err("not_found", 404, "ORDER_NOT_FOUND", f"未找到订单: {oid}", trace_id)
            if order["userId"] != uid:
                return self._err("business_error", 403, "ORDER_OWNERSHIP_MISMATCH", "该订单不属于当前用户", trace_id)
            tickets = [
                copy.deepcopy(self.tickets_by_request[rid])
                for rid in self.ticket_order
                if self.tickets_by_request[rid]["orderId"] == oid
            ]
            if tool_name == "get_refund_diagnosis":
                for ticket in tickets:
                    ticket.setdefault("failures", 0)
                return self._ok({**copy.deepcopy(order), "tickets": tickets}, trace_id)
            return self._ok({"orderId": oid, "tickets": tickets}, trace_id)

        if tool_name == "get_partial_refund_rules":
            return self._ok(copy.deepcopy(self.rules), trace_id)

        if tool_name == "get_ticket_by_request_id":
            rid = args["request_id"]
            if self._lookup_faults:
                fault = self._lookup_faults.popleft()
                if fault == "TIMEOUT":
                    return self._err("timeout", None, "TOOL_TIMEOUT", "GET /api/tickets/by-request 超时", trace_id)
            ticket = self.tickets_by_request.get(rid)
            if not ticket:
                return self._err("not_found", 404, "TICKET_NOT_FOUND", f"未找到工单: {rid}", trace_id)
            return self._ok(self._serialize_ticket(ticket, False), trace_id)

        if tool_name == "create_aftersales_ticket":
            fault = self._create_faults.popleft() if self._create_faults else "OK"
            if fault == "TIMEOUT_BEFORE_COMMIT":
                return self._err("timeout", None, "TOOL_TIMEOUT", "POST /api/tickets 超时（未提交）", trace_id)

            res = self._create_ticket_core(args, trace_id)
            if fault == "TIMEOUT_AFTER_COMMIT" and res["ok"]:
                return self._err("timeout", None, "TOOL_TIMEOUT", "POST /api/tickets 超时（已提交但响应延迟）", trace_id)
            return res

        return self._err("server_error", 500, "UNKNOWN_TOOL", f"未知工具: {tool_name}", trace_id)

    def _create_ticket_core(self, args: dict[str, Any], trace_id: str) -> dict[str, Any]:
        rid = str(args["request_id"]).strip()
        uid = str(args["user_id"]).strip()
        oid = str(args["order_id"]).strip()
        iid = str(args["order_item_id"]).strip()
        qty = int(args["quantity"])
        reason_code = str(args["reason_code"]).strip().upper()
        reason_detail = str(args.get("reason_detail") or "")
        req_hash = _request_hash(uid, oid, iid, qty, reason_code)

        if rid in self.tickets_by_request:
            existing = self.tickets_by_request[rid]
            if existing.get("requestHash") != req_hash:
                return self._err("business_error", 409, "IDEMPOTENCY_CONFLICT", "相同 requestId 携带不同内容", trace_id)
            return self._ok(self._serialize_ticket(existing, True), trace_id, http_status=200)

        order = self.orders.get(oid)
        if not order:
            return self._err("not_found", 404, "ORDER_NOT_FOUND", f"未找到订单: {oid}", trace_id)
        if order["userId"] != uid:
            return self._err("business_error", 403, "ORDER_OWNERSHIP_MISMATCH", "该订单不属于当前用户", trace_id)
        if order["status"] not in self.rules["eligibleOrderStatuses"]:
            return self._err("business_error", 409, "ORDER_STATUS_NOT_ELIGIBLE", "订单状态不支持部分退款", trace_id)
        days = int(order.get("_deliveredDaysAgo", 0))
        if days > int(self.rules["aftersalesWindowDays"]):
            return self._err("business_error", 409, "AFTERSALES_WINDOW_EXPIRED", "超过售后申请时效", trace_id)

        item = next((i for i in order["items"] if i["orderItemId"] == iid), None)
        if not item:
            return self._err("business_error", 400, "ORDER_ITEM_NOT_FOUND", f"未找到商品明细: {iid}", trace_id)

        avail_qty = self._item_available_qty(item)
        if qty <= 0 or qty > avail_qty:
            return self._err(
                "business_error",
                409,
                "INSUFFICIENT_REFUND_QUOTA",
                f"剩余可退数量为 {avail_qty}，无法退 {qty} 件",
                trace_id,
            )

        amount_cents = (
            self._item_available_cents(item) if qty == avail_qty else int(item["unitPriceCents"]) * qty
        )
        if amount_cents <= 0 or amount_cents > self._order_available_cents(order):
            return self._err("business_error", 409, "INSUFFICIENT_REFUND_QUOTA", "订单剩余可退金额不足", trace_id)

        review_reasons: list[str] = []
        if amount_cents > int(self.rules["autoApproveMaxAmountCents"]):
            review_reasons.append("R1_HIGH_AMOUNT")
        if reason_code in self.rules["manualReviewReasonCodes"]:
            review_reasons.append("R2_SENSITIVE_REASON")
        if days > int(self.rules["autoApproveMaxDaysSinceDelivered"]):
            review_reasons.append("R3_EXTENDED_WINDOW")
        review_required = bool(review_reasons)

        item["reservedQuantity"] += qty
        item["reservedAmountCents"] += amount_cents
        order["reservedAmountCents"] += amount_cents

        self._seq += 1
        ticket = {
            "ticketId": f"TKT-SBX-{self._seq:04d}",
            "requestId": rid,
            "requestHash": req_hash,
            "userId": uid,
            "orderId": oid,
            "orderItemId": iid,
            "productName": item["productName"],
            "quantity": qty,
            "refundAmountCents": amount_cents,
            "reasonCode": reason_code,
            "reasonDetail": reason_detail,
            "status": "PENDING_REVIEW" if review_required else "APPROVED",
            "reviewRequired": review_required,
            "reviewReason": ",".join(review_reasons) if review_required else None,
            "traceId": trace_id,
        }
        self.tickets_by_request[rid] = ticket
        self.ticket_order.append(rid)
        return self._ok(self._serialize_ticket(ticket, False), trace_id, http_status=201)

    def get_snapshot(self, order_id: str) -> dict[str, Any]:
        """返回指定订单的当前工单与额度快照，供回归运行器做精确断言。"""
        order = self.orders[order_id]
        all_tickets = [
            copy.deepcopy(self.tickets_by_request[rid])
            for rid in self.ticket_order
            if self.tickets_by_request[rid]["orderId"] == order_id
        ]
        new_tickets = [t for t in all_tickets if t["requestId"] not in self.initial_request_ids]
        return {
            "order": self._serialize_order(order),
            "all_tickets": all_tickets,
            "new_tickets": new_tickets,
        }
