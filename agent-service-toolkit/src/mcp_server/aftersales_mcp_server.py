"""使用 FastMCP 和 httpx 将 Java 售后接口提供给 Agent。

启动方式（stdio 传输，通常由 MCP Client 自动拉起子进程）：
    python src/mcp_server/aftersales_mcp_server.py

环境变量：
    AFTERSALES_JAVA_BASE_URL       Java 后端地址，默认 http://127.0.0.1:8081
    AFTERSALES_HTTP_TIMEOUT_SECONDS HTTP 超时秒数，默认 5.0
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any
from uuid import uuid4

import httpx
from mcp.server.fastmcp import FastMCP

# MCP 使用 stdio 传输，stdout 必须严格保留给 JSON-RPC 帧，日志统一输出到 stderr
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s.%(msecs)03d %(levelname)-5s [mcp-server] %(name)s - %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    stream=sys.stderr,
    force=True,
)
logger = logging.getLogger("aftersales_mcp_server")

mcp = FastMCP("aftersales-mcp-server")

_SHARED_HTTP_CLIENT: httpx.AsyncClient | None = None


def _is_local_url(url: str) -> bool:
    lower = url.lower()
    return any(h in lower for h in ("//127.0.0.1", "//localhost", "//[::1]"))


def _get_http_client() -> httpx.AsyncClient:
    """复用常驻 HTTP 连接池（Keep-Alive），且对本机回环地址禁用系统代理探测以避免 Windows 代理卡顿。"""
    global _SHARED_HTTP_CLIENT
    if _SHARED_HTTP_CLIENT is None or _SHARED_HTTP_CLIENT.is_closed:
        _SHARED_HTTP_CLIENT = httpx.AsyncClient(
            trust_env=not _is_local_url(_get_base_url()),
            limits=httpx.Limits(max_keepalive_connections=10, max_connections=20),
        )
    return _SHARED_HTTP_CLIENT


def _get_base_url() -> str:
    return os.getenv("AFTERSALES_JAVA_BASE_URL", "http://127.0.0.1:8081").rstrip("/")


def _get_timeout_seconds() -> float:
    raw = os.getenv("AFTERSALES_HTTP_TIMEOUT_SECONDS", "5.0")
    try:
        return max(0.05, float(raw))
    except ValueError:
        return 5.0


def _ensure_trace_id(trace_id: str | None) -> str:
    if trace_id and trace_id.strip():
        return trace_id.strip()
    return f"trc-{uuid4().hex[:12]}"


def _safe_json(resp: httpx.Response) -> Any:
    try:
        return resp.json()
    except ValueError:
        return {"message": resp.text}


async def _request_java(
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    trace_id: str | None = None,
    timeout_seconds: float | None = None,
    approval: str | None = None,
) -> dict[str, Any]:
    """统一调用 Java REST API，并将所有结果归类为标准信封结构。

    返回字段：
        ok: bool
        status: "ok" | "business_error" | "not_found" | "server_error" | "timeout" | "transport_error"
        httpStatus: int | None
        errorCode: str | None
        message: str
        traceId: str
        data: Any
        details: dict | None
    """
    eff_trace_id = _ensure_trace_id(trace_id)
    eff_timeout = timeout_seconds if timeout_seconds is not None else _get_timeout_seconds()
    url = f"{_get_base_url()}{path}"
    headers = {"X-Trace-Id": eff_trace_id}
    if approval:
        headers["X-Refund-Approval"] = approval

    logger.info(
        "[traceId=%s] MCP -> Java %s %s (timeout=%.2fs)",
        eff_trace_id,
        method,
        path,
        eff_timeout,
    )

    try:
        client = _get_http_client()
        resp = await client.request(
            method=method,
            url=url,
            params=params,
            json=json_body,
            headers=headers,
            timeout=eff_timeout,
        )
    except httpx.TimeoutException:
        logger.warning(
            "[traceId=%s] MCP timeout waiting for Java %s %s (timeout=%.2fs)",
            eff_trace_id,
            method,
            path,
            eff_timeout,
        )
        return {
            "ok": False,
            "status": "timeout",
            "httpStatus": None,
            "errorCode": "TOOL_TIMEOUT",
            "message": "调用 Java 售后接口超时，后端可能已提交事务，请先按 request_id 反查工单状态。",
            "traceId": eff_trace_id,
            "data": None,
            "details": {
                "method": method,
                "path": path,
                "timeoutSeconds": eff_timeout,
            },
        }
    except httpx.RequestError as exc:
        logger.error("[traceId=%s] Java request transport error: %s", eff_trace_id, exc)
        return {
            "ok": False,
            "status": "transport_error",
            "httpStatus": None,
            "errorCode": "BACKEND_UNAVAILABLE",
            "message": f"无法连接 Java 售后后端服务：{exc}",
            "traceId": eff_trace_id,
            "data": None,
            "details": {"method": method, "path": path},
        }

    resp_trace_id = resp.headers.get("X-Trace-Id", eff_trace_id)
    payload = _safe_json(resp)

    if 200 <= resp.status_code < 300:
        logger.info(
            "[traceId=%s] MCP <- Java %s %s httpStatus=%d status=ok",
            resp_trace_id,
            method,
            path,
            resp.status_code,
        )
        return {
            "ok": True,
            "status": "ok",
            "httpStatus": resp.status_code,
            "errorCode": None,
            "message": "OK",
            "traceId": resp_trace_id,
            "data": payload,
            "details": None,
        }

    error_code = payload.get("errorCode") if isinstance(payload, dict) else None
    message = (
        payload.get("message")
        if isinstance(payload, dict) and payload.get("message")
        else f"Java 后端返回 HTTP {resp.status_code}"
    )
    details = payload.get("details") if isinstance(payload, dict) else None

    if resp.status_code == 404:
        category = "not_found"
        error_code = error_code or "NOT_FOUND"
    elif 400 <= resp.status_code < 500:
        category = "business_error"
        error_code = error_code or "BUSINESS_ERROR"
    else:
        category = "server_error"
        error_code = error_code or "SERVER_ERROR"

    logger.info(
        "[traceId=%s] MCP <- Java %s %s httpStatus=%d status=%s errorCode=%s",
        resp_trace_id,
        method,
        path,
        resp.status_code,
        category,
        error_code,
    )
    return {
        "ok": False,
        "status": category,
        "httpStatus": resp.status_code,
        "errorCode": error_code,
        "message": message,
        "traceId": resp_trace_id,
        "data": None,
        "details": details,
    }


@mcp.tool()
async def list_user_orders(user_id: str, trace_id: str | None = None) -> dict[str, Any]:
    """查询指定用户的订单摘要列表（对应 GET /api/orders?userId=...）。"""
    return await _request_java(
        "GET",
        "/api/orders",
        params={"userId": user_id},
        trace_id=trace_id,
    )


@mcp.tool()
async def get_aftersales_context(order_id: str, user_id: str, trace_id: str | None = None):
    """查询订单、物流、退款记录、实时额度及售后期限。"""
    return await _request_java("GET", f"/api/orders/{order_id}/context",
                               params={"userId": user_id}, trace_id=trace_id)


@mcp.tool()
async def get_order_detail(
    order_id: str,
    user_id: str,
    trace_id: str | None = None,
) -> dict[str, Any]:
    """查询指定订单的详情、签收时间以及每个商品的实时可退数量与金额。"""
    return await _request_java(
        "GET",
        f"/api/orders/{order_id}",
        params={"userId": user_id},
        trace_id=trace_id,
    )


@mcp.tool()
async def get_order_refund_history(
    order_id: str,
    user_id: str,
    trace_id: str | None = None,
) -> dict[str, Any]:
    """查询指定订单的历史退款和售后工单记录。"""
    return await _request_java(
        "GET",
        f"/api/orders/{order_id}/refund-history",
        params={"userId": user_id},
        trace_id=trace_id,
    )


@mcp.tool()
async def get_refund_diagnosis(order_id: str, user_id: str, trace_id: str | None = None) -> dict[str, Any]:
    """查询本人订单的退款金额、审核状态与异步任务进度。"""
    return await _request_java(
        "GET", f"/api/orders/{order_id}/refund-diagnosis",
        params={"userId": user_id}, trace_id=trace_id,
    )


@mcp.tool()
async def get_partial_refund_rules(trace_id: str | None = None, quote: dict[str, Any] | None = None) -> dict[str, Any]:
    """查询平台的部分退款业务规则（售后时效、自动通过金额上限、人工审核触发原因等）。"""
    if quote is not None:
        return await _request_java("GET", "/api/tickets/quote", params=quote, trace_id=trace_id)
    return await _request_java(
        "GET",
        "/api/rules/partial-refund",
        trace_id=trace_id,
    )


@mcp.tool()
async def create_aftersales_ticket(
    request_id: str,
    user_id: str,
    order_id: str,
    order_item_id: str,
    quantity: int,
    reason_code: str,
    reason_detail: str = "",
    session_id: str | None = None,
    checkpoint_id: str | None = None,
    amount_cents: int | None = None,
    approval: str | None = None,
    trace_id: str | None = None,
) -> dict[str, Any]:
    """创建部分退款售后工单（金额由 Java 后端权威计算，request_id 保证幂等）。"""
    body = {
        "requestId": request_id,
        "userId": user_id,
        "orderId": order_id,
        "orderItemId": order_item_id,
        "quantity": quantity,
        "reasonCode": reason_code,
        "reasonDetail": reason_detail,
        "sessionId": session_id, "checkpointId": checkpoint_id, "amountCents": amount_cents,
    }
    return await _request_java(
        "POST",
        "/api/tickets",
        json_body=body,
        approval=approval,
        trace_id=trace_id,
    )


@mcp.tool()
async def get_ticket_by_request_id(
    request_id: str,
    trace_id: str | None = None,
) -> dict[str, Any]:
    """按幂等键 request_id 反查工单状态（超时恢复核心工具）。"""
    return await _request_java(
        "GET",
        f"/api/tickets/by-request/{request_id}",
        trace_id=trace_id,
    )


if __name__ == "__main__":
    mcp.run(transport="stdio")
