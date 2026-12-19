"""第 8 天验收测试：售后 MCP Server + MCP Client 对接真实 Java 服务及三类异常区分。

验收项：
1. MCP Client 能通过 stdio 发现全部 6 个工具并调用真实 Java Spring Boot 服务（:8081）。
2. Agent 侧通过统一返回信封与 classify_tool_outcome() 能明确区分：
   - 额度不足（INSUFFICIENT_QUOTA）
   - 未查到工单（TICKET_NOT_FOUND）
   - 工具超时（TOOL_TIMEOUT）
"""

from __future__ import annotations

import asyncio
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from uuid import uuid4

from mcp_server.mcp_client import (
    AftersalesMcpClient,
    classify_tool_outcome,
)


class _SlowHandler(BaseHTTPRequestHandler):
    """本地慢响应 HTTP 桩，用于模拟 Java 接口超时。"""

    def do_POST(self) -> None:  # noqa: N802
        time.sleep(0.6)
        self.send_response(201)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"ticketId":"TKT-LATE"}')

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return


async def test_mcp_lists_all_six_tools() -> None:
    client = AftersalesMcpClient()
    names = await client.list_tool_names()
    expected = {
        "list_user_orders",
        "get_order_detail",
        "get_order_refund_history",
        "get_refund_diagnosis",
        "get_partial_refund_rules",
        "create_aftersales_ticket",
        "get_ticket_by_request_id",
    }
    assert expected.issubset(set(names)), f"缺少工具: {expected - set(names)}"


async def test_mcp_calls_real_java_service() -> None:
    client = AftersalesMcpClient()

    # 1. 查询规则
    rules_res = await client.call_tool("get_partial_refund_rules", {"trace_id": "trc-day8-rules"})
    assert classify_tool_outcome(rules_res) == "OK", rules_res
    assert rules_res["data"]["aftersalesWindowDays"] == 15

    # 2. 查询用户 U-1001 订单列表
    orders_res = await client.call_tool(
        "list_user_orders",
        {"user_id": "U-1001", "trace_id": "trc-day8-orders"},
    )
    assert classify_tool_outcome(orders_res) == "OK", orders_res
    order_ids = [o["orderId"] for o in orders_res["data"]]
    assert "ORD-20261201-001" in order_ids
    assert "ORD-20261202-002" in order_ids

    # 3. 查询订单详情与历史退款
    detail_res = await client.call_tool(
        "get_order_detail",
        {"order_id": "ORD-20261201-001", "user_id": "U-1001"},
    )
    assert classify_tool_outcome(detail_res) == "OK", detail_res
    assert detail_res["data"]["orderId"] == "ORD-20261201-001"

    hist_res = await client.call_tool(
        "get_order_refund_history",
        {"order_id": "ORD-20261202-002", "user_id": "U-1001"},
    )
    assert classify_tool_outcome(hist_res) == "OK", hist_res
    assert len(hist_res["data"]["tickets"]) >= 1

    # 4. 创建一张真实工单（杯刷退 1 件 = 1500 分）并按 request_id 反查
    req_id = f"req-day8-{uuid4().hex[:10]}"
    create_res = await client.call_tool(
        "create_aftersales_ticket",
        {
            "request_id": req_id,
            "user_id": "U-1001",
            "order_id": "ORD-20261201-001",
            "order_item_id": "ITEM-001-C",
            "quantity": 1,
            "reason_code": "WRONG_ITEM",
            "reason_detail": "Day 8 MCP 联调测试：杯刷寄错 1 件",
            "trace_id": "trc-day8-create",
        },
    )
    assert classify_tool_outcome(create_res) == "OK", create_res
    assert create_res["data"]["refundAmountCents"] == 1500
    ticket_id = create_res["data"]["ticketId"]

    lookup_res = await client.call_tool(
        "get_ticket_by_request_id",
        {"request_id": req_id, "trace_id": "trc-day8-lookup"},
    )
    assert classify_tool_outcome(lookup_res) == "OK", lookup_res
    assert lookup_res["data"]["ticketId"] == ticket_id


async def test_mcp_distinguishes_insufficient_quota() -> None:
    """验收重点 A：额度不足（ORD-20261202-002 的纯棉 T 恤仅剩 1 件可退，申请退 2 件）。"""
    client = AftersalesMcpClient()
    res = await client.call_tool(
        "create_aftersales_ticket",
        {
            "request_id": f"req-day8-over-{uuid4().hex[:8]}",
            "user_id": "U-1001",
            "order_id": "ORD-20261202-002",
            "order_item_id": "ITEM-002-A",
            "quantity": 2,
            "reason_code": "DISLIKED",
            "reason_detail": "测试额度不足拒绝",
            "trace_id": "trc-day8-quota",
        },
    )
    assert res["ok"] is False
    assert res["status"] == "business_error"
    assert res["httpStatus"] == 409
    assert res["errorCode"] == "INSUFFICIENT_REFUND_QUOTA"
    assert classify_tool_outcome(res) == "INSUFFICIENT_QUOTA"


async def test_mcp_distinguishes_ticket_not_found() -> None:
    """验收重点 B：按不存在的 request_id 反查，返回未查到工单。"""
    client = AftersalesMcpClient()
    res = await client.call_tool(
        "get_ticket_by_request_id",
        {
            "request_id": f"req-not-exist-{uuid4().hex[:8]}",
            "trace_id": "trc-day8-notfound",
        },
    )
    assert res["ok"] is False
    assert res["status"] == "not_found"
    assert res["httpStatus"] == 404
    assert res["errorCode"] == "TICKET_NOT_FOUND"
    assert classify_tool_outcome(res) == "TICKET_NOT_FOUND"


async def test_mcp_distinguishes_tool_timeout() -> None:
    """验收重点 C：后端响应超过 MCP 超时阈值，返回 TOOL_TIMEOUT。"""
    server = HTTPServer(("127.0.0.1", 0), _SlowHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        slow_client = AftersalesMcpClient(
            java_base_url=f"http://127.0.0.1:{port}",
            timeout_seconds=0.15,
        )
        res = await slow_client.call_tool(
            "create_aftersales_ticket",
            {
                "request_id": "req-day8-timeout-001",
                "user_id": "U-1001",
                "order_id": "ORD-20261201-001",
                "order_item_id": "ITEM-001-A",
                "quantity": 1,
                "reason_code": "WRONG_ITEM",
                "reason_detail": "测试工具超时",
                "trace_id": "trc-day8-timeout",
            },
        )
        assert res["ok"] is False
        assert res["status"] == "timeout"
        assert res["httpStatus"] is None
        assert res["errorCode"] == "TOOL_TIMEOUT"
        assert classify_tool_outcome(res) == "TOOL_TIMEOUT"
    finally:
        server.shutdown()
        server.server_close()


async def _run_all() -> None:
    await test_mcp_lists_all_six_tools()
    print("[PASS] 1. MCP 工具发现校验通过（6 个售后工具全部就绪）")

    await test_mcp_calls_real_java_service()
    print("[PASS] 2. MCP 调用真实 Java 服务通过（查规则/订单/明细/历史 + 真实建单与反查）")

    await test_mcp_distinguishes_insufficient_quota()
    print("[PASS] 3. 异常区分 A 通过：额度不足 -> status=business_error, classify=INSUFFICIENT_QUOTA")

    await test_mcp_distinguishes_ticket_not_found()
    print("[PASS] 4. 异常区分 B 通过：未查到工单 -> status=not_found, classify=TICKET_NOT_FOUND")

    await test_mcp_distinguishes_tool_timeout()
    print("[PASS] 5. 异常区分 C 通过：工具超时 -> status=timeout, classify=TOOL_TIMEOUT")


if __name__ == "__main__":
    asyncio.run(_run_all())
