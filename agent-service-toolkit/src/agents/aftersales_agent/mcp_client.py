"""第 9 天：售后 Agent 的 MCP 工具防腐适配层（Anti-Corruption Layer / Adapter）。

职责：
1. 默认通过标准 MCP stdio 协议（AftersalesMcpClient -> aftersales_mcp_server.py）调用真实 Java 服务。
2. 抹平 Java 列表摘要 DTO（OrderSummaryResponse.productNames）与明细 DTO 的结构差异，
   向上层 LangGraph 状态机暴露稳定、统一的领域字典契约。
3. 统一透传 trace_id，并复用 classify_tool_outcome() 将返回结果归类为确定性决策标签。
4. 支持通过 RunnableConfig.configurable 注入自定义 mcp_client（便于超时/故障注入测试）
   或显式开启 use_mock_tools=True（用于离线纯状态机单测）。
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from langchain_core.runnables import RunnableConfig

from agents.aftersales_agent.mock_tools import (
    mock_get_order_detail,
    mock_get_order_refund_history,
    mock_get_partial_refund_rules,
    mock_list_user_orders,
)
from mcp_server.mcp_client import AftersalesMcpClient, classify_tool_outcome

_DEFAULT_MCP_CLIENT = AftersalesMcpClient()


def ensure_trace_id(existing_trace_id: str | None = None, config: RunnableConfig | None = None) -> str:
    """获取或生成当前会话轮次对应的 trace_id，用于贯穿 LangGraph -> MCP -> Java。"""
    if existing_trace_id and existing_trace_id.strip():
        return existing_trace_id.strip()
    configurable = (config or {}).get("configurable") or {}
    cfg_trace = configurable.get("trace_id")
    if isinstance(cfg_trace, str) and cfg_trace.strip():
        return cfg_trace.strip()
    return f"trc-{uuid4().hex[:12]}"


def _use_mock_tools(config: RunnableConfig | None) -> bool:
    configurable = (config or {}).get("configurable") or {}
    return bool(configurable.get("use_mock_tools", False))


def _resolve_mcp_client(config: RunnableConfig | None) -> Any:
    configurable = (config or {}).get("configurable") or {}
    injected = configurable.get("mcp_client")
    if injected is not None and callable(getattr(injected, "call_tool", None)):
        return injected
    java_base_url = configurable.get("java_base_url")
    timeout_seconds = configurable.get("mcp_timeout_seconds")
    if java_base_url is not None or timeout_seconds is not None:
        return AftersalesMcpClient(
            java_base_url=java_base_url,
            timeout_seconds=timeout_seconds,
        )
    return _DEFAULT_MCP_CLIENT


def _normalize_order_summary(raw_order: dict[str, Any]) -> dict[str, Any]:
    """将 Java OrderSummaryResponse（含 productNames）与 Mock 订单结构统一归一化。

    归一化后每条订单摘要保证同时具备：
    - productNames: list[str]
    - items: list[dict]（至少含 productName，供商品名关键词反查复用同一匹配逻辑）
    """
    normalized = dict(raw_order)
    raw_items = normalized.get("items")
    raw_names = normalized.get("productNames")

    if isinstance(raw_items, list) and raw_items:
        product_names = [
            str(item.get("productName", ""))
            for item in raw_items
            if isinstance(item, dict) and item.get("productName")
        ]
        normalized["productNames"] = product_names
    elif isinstance(raw_names, list):
        product_names = [str(name) for name in raw_names if name]
        normalized["productNames"] = product_names
        normalized["items"] = [{"productName": name} for name in product_names]
    else:
        normalized["productNames"] = []
        normalized["items"] = []

    return normalized


async def fetch_user_orders(
    user_id: str,
    *,
    trace_id: str | None = None,
    config: RunnableConfig | None = None,
) -> dict[str, Any]:
    """查询指定用户的订单摘要列表，返回统一结构。"""
    eff_trace_id = ensure_trace_id(trace_id, config)
    if _use_mock_tools(config):
        mock_res = mock_list_user_orders(user_id)
        orders = [_normalize_order_summary(o) for o in mock_res.get("orders", [])]
        return {
            "ok": True,
            "outcome": "OK",
            "traceId": eff_trace_id,
            "orders": orders,
            "message": "OK",
            "errorCode": None,
        }

    client = _resolve_mcp_client(config)
    res = await client.call_tool(
        "list_user_orders",
        {"user_id": user_id, "trace_id": eff_trace_id},
    )
    outcome = classify_tool_outcome(res)
    if outcome == "OK":
        raw_list = res.get("data") if isinstance(res.get("data"), list) else []
        orders = [_normalize_order_summary(o) for o in raw_list if isinstance(o, dict)]
        return {
            "ok": True,
            "outcome": outcome,
            "traceId": res.get("traceId") or eff_trace_id,
            "orders": orders,
            "message": "OK",
            "errorCode": None,
        }

    return {
        "ok": False,
        "outcome": outcome,
        "traceId": res.get("traceId") or eff_trace_id,
        "orders": [],
        "message": res.get("message") or "查询订单列表失败",
        "errorCode": res.get("errorCode"),
    }


async def fetch_order_detail(
    order_id: str,
    user_id: str,
    *,
    trace_id: str | None = None,
    config: RunnableConfig | None = None,
) -> dict[str, Any]:
    """查询订单详情与每个商品明细的实时可退数量、金额。"""
    eff_trace_id = ensure_trace_id(trace_id, config)
    if _use_mock_tools(config):
        mock_res = mock_get_order_detail(order_id, user_id)
        if mock_res.get("ok"):
            return {
                "ok": True,
                "outcome": "OK",
                "traceId": eff_trace_id,
                "order": mock_res["order"],
                "message": "OK",
                "errorCode": None,
            }
        err_code = mock_res.get("errorCode")
        outcome = (
            "OWNERSHIP_MISMATCH"
            if err_code == "ORDER_OWNERSHIP_MISMATCH"
            else "ORDER_NOT_FOUND"
        )
        return {
            "ok": False,
            "outcome": outcome,
            "traceId": eff_trace_id,
            "order": None,
            "message": mock_res.get("message") or "订单查询失败",
            "errorCode": err_code,
        }

    client = _resolve_mcp_client(config)
    res = await client.call_tool(
        "get_order_detail",
        {"order_id": order_id, "user_id": user_id, "trace_id": eff_trace_id},
    )
    outcome = classify_tool_outcome(res)
    if outcome == "OK" and isinstance(res.get("data"), dict):
        return {
            "ok": True,
            "outcome": outcome,
            "traceId": res.get("traceId") or eff_trace_id,
            "order": res["data"],
            "message": "OK",
            "errorCode": None,
        }

    return {
        "ok": False,
        "outcome": outcome,
        "traceId": res.get("traceId") or eff_trace_id,
        "order": None,
        "message": res.get("message") or "订单详情查询失败",
        "errorCode": res.get("errorCode"),
    }


async def submit_aftersales_ticket(
    *,
    request_id: str,
    user_id: str,
    order_id: str,
    order_item_id: str,
    quantity: int,
    reason_code: str,
    reason_detail: str = "",
    trace_id: str | None = None,
    config: RunnableConfig | None = None,
) -> dict[str, Any]:
    """通过 MCP 调用 Java 创建售后工单（金额由 Java 权威计算，request_id 保证幂等）。"""
    eff_trace_id = ensure_trace_id(trace_id, config)
    if _use_mock_tools(config):
        # 离线单测兜底模拟返回
        detail = mock_get_order_detail(order_id, user_id)
        unit_price = 0
        if detail.get("ok"):
            for item in detail["order"].get("items", []):
                if item["orderItemId"] == order_item_id:
                    unit_price = int(item.get("unitPriceCents", 0))
                    break
        refund_cents = unit_price * quantity
        review_reasons: list[str] = []
        if refund_cents > 10000:
            review_reasons.append("R1_HIGH_AMOUNT")
        if reason_code in ("DAMAGED", "QUALITY_ISSUE"):
            review_reasons.append("R2_SENSITIVE_REASON")
        review_required = bool(review_reasons)
        return {
            "ok": True,
            "outcome": "OK",
            "traceId": eff_trace_id,
            "ticket": {
                "ticketId": f"TKT-MOCK-{request_id[-6:].upper()}",
                "requestId": request_id,
                "orderId": order_id,
                "orderItemId": order_item_id,
                "quantity": quantity,
                "refundAmountCents": refund_cents,
                "reasonCode": reason_code,
                "reasonDetail": reason_detail,
                "status": "PENDING_REVIEW" if review_required else "APPROVED",
                "reviewRequired": review_required,
                "reviewReason": ",".join(review_reasons) if review_required else None,
                "idempotentReplay": False,
                "traceId": eff_trace_id,
            },
            "message": "OK",
            "errorCode": None,
            "details": None,
        }

    client = _resolve_mcp_client(config)
    res = await client.call_tool(
        "create_aftersales_ticket",
        {
            "request_id": request_id,
            "user_id": user_id,
            "order_id": order_id,
            "order_item_id": order_item_id,
            "quantity": quantity,
            "reason_code": reason_code,
            "reason_detail": reason_detail,
            "trace_id": eff_trace_id,
        },
    )
    outcome = classify_tool_outcome(res)
    if outcome == "OK" and isinstance(res.get("data"), dict):
        return {
            "ok": True,
            "outcome": outcome,
            "traceId": res.get("traceId") or eff_trace_id,
            "ticket": res["data"],
            "message": "OK",
            "errorCode": None,
            "details": None,
        }

    return {
        "ok": False,
        "outcome": outcome,
        "traceId": res.get("traceId") or eff_trace_id,
        "ticket": None,
        "message": res.get("message") or "创建售后工单失败",
        "errorCode": res.get("errorCode"),
        "details": res.get("details"),
    }


async def fetch_order_refund_history(
    order_id: str,
    user_id: str,
    *,
    trace_id: str | None = None,
    config: RunnableConfig | None = None,
) -> dict[str, Any]:
    """查询指定订单的历史退款和售后工单记录（用于向用户解释为何剩余额度为 0 或不足）。"""
    eff_trace_id = ensure_trace_id(trace_id, config)
    if _use_mock_tools(config):
        mock_res = mock_get_order_refund_history(order_id, user_id)
        if mock_res.get("ok"):
            return {
                "ok": True,
                "outcome": "OK",
                "traceId": eff_trace_id,
                "tickets": mock_res.get("tickets", []),
                "message": "OK",
                "errorCode": None,
            }
        err_code = mock_res.get("errorCode")
        outcome = (
            "OWNERSHIP_MISMATCH"
            if err_code == "ORDER_OWNERSHIP_MISMATCH"
            else "ORDER_NOT_FOUND"
        )
        return {
            "ok": False,
            "outcome": outcome,
            "traceId": eff_trace_id,
            "tickets": [],
            "message": mock_res.get("message") or "查询历史退款记录失败",
            "errorCode": err_code,
        }

    client = _resolve_mcp_client(config)
    res = await client.call_tool(
        "get_order_refund_history",
        {"order_id": order_id, "user_id": user_id, "trace_id": eff_trace_id},
    )
    outcome = classify_tool_outcome(res)
    if outcome == "OK" and isinstance(res.get("data"), dict):
        tickets = res["data"].get("tickets")
        if (res["data"].get("orderId") != order_id or not isinstance(tickets, list)
                or not all(isinstance(t, dict) and t.get("ticketId")
                           and type(t.get("refundAmountCents")) is int and t.get("status")
                           and (t.get("productName") or t.get("orderItemId")) for t in tickets)):
            return {"ok": False, "outcome": "INVALID_RESPONSE", "tickets": [],
                    "traceId": eff_trace_id, "message": "退款记录与查询订单不匹配或格式不完整。"}
        return {
            "ok": True,
            "outcome": outcome,
            "traceId": res.get("traceId") or eff_trace_id,
            "tickets": tickets if isinstance(tickets, list) else [],
            "message": "OK",
            "errorCode": None,
        }

    return {
        "ok": False,
        "outcome": outcome,
        "traceId": res.get("traceId") or eff_trace_id,
        "tickets": [],
        "message": res.get("message") or "查询历史退款记录失败",
        "errorCode": res.get("errorCode"),
    }


async def fetch_partial_refund_rules(
    *,
    trace_id: str | None = None,
    config: RunnableConfig | None = None,
) -> dict[str, Any]:
    """动态查询平台部分退款规则（售后时效、自动通过上限、人工审核原因等），避免硬编码在 Prompt。"""
    eff_trace_id = ensure_trace_id(trace_id, config)
    if _use_mock_tools(config):
        mock_res = mock_get_partial_refund_rules()
        return {
            "ok": True,
            "outcome": "OK",
            "traceId": eff_trace_id,
            "rules": mock_res.get("rules", {}),
            "message": "OK",
            "errorCode": None,
        }

    client = _resolve_mcp_client(config)
    res = await client.call_tool(
        "get_partial_refund_rules",
        {"trace_id": eff_trace_id},
    )
    outcome = classify_tool_outcome(res)
    if outcome == "OK" and isinstance(res.get("data"), dict):
        return {
            "ok": True,
            "outcome": outcome,
            "traceId": res.get("traceId") or eff_trace_id,
            "rules": res["data"],
            "message": "OK",
            "errorCode": None,
        }

    return {
        "ok": False,
        "outcome": outcome,
        "traceId": res.get("traceId") or eff_trace_id,
        "rules": None,
        "message": res.get("message") or "查询部分退款规则失败",
        "errorCode": res.get("errorCode"),
    }


async def query_ticket_by_request_id(
    request_id: str,
    *,
    trace_id: str | None = None,
    config: RunnableConfig | None = None,
) -> dict[str, Any]:
    """按幂等键 request_id 反查工单状态（用于提交校验与第 11 天超时恢复）。"""
    eff_trace_id = ensure_trace_id(trace_id, config)
    if _use_mock_tools(config):
        return {
            "ok": False,
            "outcome": "TICKET_NOT_FOUND",
            "traceId": eff_trace_id,
            "ticket": None,
            "message": f"未查询到幂等请求号 {request_id} 对应的工单",
            "errorCode": "TICKET_NOT_FOUND",
        }
    client = _resolve_mcp_client(config)
    res = await client.call_tool(
        "get_ticket_by_request_id",
        {"request_id": request_id, "trace_id": eff_trace_id},
    )
    outcome = classify_tool_outcome(res)
    if outcome == "OK" and isinstance(res.get("data"), dict):
        return {
            "ok": True,
            "outcome": outcome,
            "traceId": res.get("traceId") or eff_trace_id,
            "ticket": res["data"],
            "message": "OK",
            "errorCode": None,
        }

    return {
        "ok": False,
        "outcome": outcome,
        "traceId": res.get("traceId") or eff_trace_id,
        "ticket": None,
        "message": res.get("message") or "未查询到对应工单",
        "errorCode": res.get("errorCode"),
    }


__all__ = [
    "AftersalesMcpClient",
    "classify_tool_outcome",
    "ensure_trace_id",
    "fetch_order_detail",
    "fetch_order_refund_history",
    "fetch_partial_refund_rules",
    "fetch_user_orders",
    "query_ticket_by_request_id",
    "submit_aftersales_ticket",
]
