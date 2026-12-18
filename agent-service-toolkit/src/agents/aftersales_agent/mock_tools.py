"""Day 7 Mock 工具：基于第 2 天模拟订单数据返回固定结果。

设计原则：
1. 函数签名和返回字段尽量与第 3 天 Java REST API（以及第 8 天 MCP 工具）保持一致，
   这样第 9 天把 Mock 工具替换成真实 MCP 工具时，上层状态机几乎不用改动。
2. 每次调用都返回深拷贝，避免状态修改污染测试数据。
"""

from __future__ import annotations

import copy
import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from langchain_core.tools import tool

# 定位仓库根目录下的 docs/day2-mock-orders.json
_MOCK_DATA_PATH = (
    Path(__file__).resolve().parents[4] / "docs" / "day2-mock-orders.json"
)


@lru_cache(maxsize=1)
def _load_seed_data() -> dict[str, Any]:
    with _MOCK_DATA_PATH.open("r", encoding="utf-8") as f:
        return json.load(f)


def mock_list_user_orders(user_id: str) -> dict[str, Any]:
    """查询指定用户的订单摘要列表（模拟 GET /api/orders?userId=...）。"""
    data = _load_seed_data()
    summaries: list[dict[str, Any]] = []
    for order in data["orders"]:
        if order["userId"] != user_id:
            continue
        summaries.append(
            {
                "orderId": order["orderId"],
                "userId": order["userId"],
                "status": order["status"],
                "deliveredAt": order["deliveredAt"],
                "paidAmountCents": order["paidAmountCents"],
                "availableAmountCents": order["availableAmountCents"],
                "items": [
                    {
                        "orderItemId": item["orderItemId"],
                        "skuId": item["skuId"],
                        "productName": item["productName"],
                        "quantity": item["quantity"],
                        "availableQuantity": item["availableQuantity"],
                        "unitPriceCents": item["unitPriceCents"],
                    }
                    for item in order["items"]
                ],
            }
        )
    return {"ok": True, "userId": user_id, "orders": copy.deepcopy(summaries)}


def mock_get_order_detail(order_id: str, user_id: str) -> dict[str, Any]:
    """查询订单详情与实时可退额度（模拟 GET /api/orders/{orderId}?userId=...）。"""
    data = _load_seed_data()
    for order in data["orders"]:
        if order["orderId"] == order_id:
            if order["userId"] != user_id:
                return {
                    "ok": False,
                    "errorCode": "ORDER_OWNERSHIP_MISMATCH",
                    "message": f"订单 {order_id} 不属于当前用户 {user_id}",
                }
            order_copy = copy.deepcopy(order)
            order_copy.pop("historicalTickets", None)
            order_copy.pop("scenario", None)
            order_copy.pop("scenarioNotes", None)
            return {"ok": True, "order": order_copy}
    return {
        "ok": False,
        "errorCode": "ORDER_NOT_FOUND",
        "message": f"未找到订单 {order_id}",
    }


def mock_get_order_refund_history(order_id: str, user_id: str) -> dict[str, Any]:
    """查询订单的历史退款工单记录（模拟 GET /api/orders/{orderId}/refund-history）。"""
    data = _load_seed_data()
    for order in data["orders"]:
        if order["orderId"] == order_id:
            if order["userId"] != user_id:
                return {
                    "ok": False,
                    "errorCode": "ORDER_OWNERSHIP_MISMATCH",
                    "message": f"订单 {order_id} 不属于当前用户 {user_id}",
                }
            return {
                "ok": True,
                "orderId": order_id,
                "tickets": copy.deepcopy(order.get("historicalTickets", [])),
            }
    return {
        "ok": False,
        "errorCode": "ORDER_NOT_FOUND",
        "message": f"未找到订单 {order_id}",
    }


def mock_get_partial_refund_rules() -> dict[str, Any]:
    """查询部分退款业务规则（模拟 GET /api/rules/partial-refund）。"""
    data = _load_seed_data()
    return {"ok": True, "rules": copy.deepcopy(data["rules"])}


# 同时封装为 LangChain @tool，方便后续绑定给 LLM 或通过 ToolNode 统一调用
@tool("list_user_orders")
def list_user_orders_tool(user_id: str) -> dict[str, Any]:
    """查询指定用户的历史订单列表，返回订单号、状态、可退金额及商品列表。"""
    return mock_list_user_orders(user_id)


@tool("get_order_detail")
def get_order_detail_tool(order_id: str, user_id: str) -> dict[str, Any]:
    """按订单号查询订单详情、签收时间和每个商品的剩余可退数量与金额。"""
    return mock_get_order_detail(order_id, user_id)


@tool("get_order_refund_history")
def get_order_refund_history_tool(order_id: str, user_id: str) -> dict[str, Any]:
    """查询指定订单的历史退款和售后工单记录。"""
    return mock_get_order_refund_history(order_id, user_id)


@tool("get_partial_refund_rules")
def get_partial_refund_rules_tool() -> dict[str, Any]:
    """查询平台的部分退款规则（售后时效、自动通过上限、需要人工审核的原因）。"""
    return mock_get_partial_refund_rules()


MOCK_TOOLS = [
    list_user_orders_tool,
    get_order_detail_tool,
    get_order_refund_history_tool,
    get_partial_refund_rules_tool,
]
