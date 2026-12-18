"""第 11 天验收测试：提交超时后的恢复流程（优先按原 request_id 反查，必要时同键有限重试）。

使用鸭子类型 FaultInjectingMcpClient 精准注入故障，覆盖 5 条核心分支：
1. 超时但后端其实已经建单 → 反查命中直接恢复，POST 绝不重复调用；
2. 超时且反查暂未查到 → 使用完全相同的 request_id 有限重试并成功；
3. 重试次数耗尽仍超时 → 停止盲目重试（防重试风暴），保留原 request_id 进入 submit_uncertain；
4. 提交超时且反查本身也超时 → 无法确认是否已建单，绝不盲目 POST 重试，进入 submit_uncertain；
5. 用户在 submit_uncertain 状态下再次回复“确认” → 优先走 GET 反查，命中后直接恢复。
"""

from __future__ import annotations

import asyncio
from collections import deque
from typing import Any

from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import MemorySaver

from agents.aftersales_agent.aftersales_agent import build_aftersales_graph
from agents.aftersales_agent.mock_tools import (
    mock_get_order_detail,
    mock_get_order_refund_history,
    mock_get_partial_refund_rules,
    mock_list_user_orders,
)


def _ok_envelope(data: Any, trace_id: str | None = "trc-test") -> dict[str, Any]:
    return {
        "ok": True,
        "status": "ok",
        "httpStatus": 200,
        "errorCode": None,
        "message": "OK",
        "traceId": trace_id or "trc-test",
        "data": data,
        "details": None,
    }


def _timeout_envelope(message: str = "调用 Java 售后接口超时") -> dict[str, Any]:
    return {
        "ok": False,
        "status": "timeout",
        "httpStatus": None,
        "errorCode": "TOOL_TIMEOUT",
        "message": message,
        "traceId": "trc-test",
        "data": None,
        "details": None,
    }


def _not_found_ticket_envelope(request_id: str) -> dict[str, Any]:
    return {
        "ok": False,
        "status": "not_found",
        "httpStatus": 404,
        "errorCode": "TICKET_NOT_FOUND",
        "message": f"未找到 requestId={request_id} 对应的工单",
        "traceId": "trc-test",
        "data": None,
        "details": None,
    }


class FaultInjectingMcpClient:
    """轻量故障注入 MCP 客户端（仅实现 call_tool 鸭子类型契约，无需拉起子进程）。"""

    def __init__(
        self,
        *,
        create_outcomes: list[str],
        lookup_outcomes: list[str],
    ) -> None:
        self._create_queue: deque[str] = deque(create_outcomes)
        self._lookup_queue: deque[str] = deque(lookup_outcomes)
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((tool_name, dict(arguments)))
        trace_id = arguments.get("trace_id") or "trc-test"

        if tool_name == "list_user_orders":
            return _ok_envelope(mock_list_user_orders(arguments["user_id"])["orders"], trace_id)
        if tool_name == "get_order_detail":
            res = mock_get_order_detail(arguments["order_id"], arguments["user_id"])
            return _ok_envelope(res["order"], trace_id)
        if tool_name == "get_order_refund_history":
            res = mock_get_order_refund_history(arguments["order_id"], arguments["user_id"])
            return _ok_envelope({"tickets": res["tickets"]}, trace_id)
        if tool_name == "get_partial_refund_rules":
            return _ok_envelope(mock_get_partial_refund_rules()["rules"], trace_id)

        if tool_name == "create_aftersales_ticket":
            behavior = self._create_queue.popleft() if self._create_queue else "TIMEOUT"
            req_id = arguments["request_id"]
            if behavior == "TIMEOUT":
                return _timeout_envelope("POST /api/tickets 超时（后端可能已提交）")
            if behavior == "OK":
                return _ok_envelope(self._make_ticket(req_id, arguments), trace_id)
            raise ValueError(f"Unknown create behavior: {behavior}")

        if tool_name == "get_ticket_by_request_id":
            behavior = self._lookup_queue.popleft() if self._lookup_queue else "NOT_FOUND"
            req_id = arguments["request_id"]
            if behavior == "FOUND":
                return _ok_envelope(self._make_ticket(req_id), trace_id)
            if behavior == "NOT_FOUND":
                return _not_found_ticket_envelope(req_id)
            if behavior == "TIMEOUT":
                return _timeout_envelope("GET /api/tickets/by-request 超时")
            raise ValueError(f"Unknown lookup behavior: {behavior}")

        raise ValueError(f"Unexpected tool: {tool_name}")

    @staticmethod
    def _make_ticket(request_id: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        return {
            "ticketId": f"TKT-RECOV-{request_id[-6:].upper()}",
            "requestId": request_id,
            "orderId": (args or {}).get("order_id", "ORD-20261201-001"),
            "orderItemId": (args or {}).get("order_item_id", "ITEM-001-C"),
            "quantity": (args or {}).get("quantity", 1),
            "refundAmountCents": 1500,
            "status": "APPROVED",
            "reviewRequired": False,
            "reviewReason": None,
        }


async def _prepare_confirming(graph: Any, cfg: dict[str, Any]) -> str:
    """走到提交前确认阶段，并返回工作流持久化的 request_id。"""
    r1 = await graph.ainvoke(
        {"messages": [HumanMessage(content="订单 ORD-20261201-001 的杯刷退 1 件，寄错了")]},
        config=cfg,
    )
    assert r1["stage"] == "confirming"
    req_id = r1["request_id"]
    assert isinstance(req_id, str) and req_id.startswith("req-")
    return req_id


async def test_1_timeout_then_lookup_finds_existing_ticket() -> None:
    """分支 1：POST 超时，但后端已建单 → GET 反查命中直接恢复，绝不重复 POST。"""
    fake = FaultInjectingMcpClient(create_outcomes=["TIMEOUT"], lookup_outcomes=["FOUND"])
    graph = build_aftersales_graph().compile(checkpointer=MemorySaver())
    cfg = {
        "configurable": {
            "thread_id": "d11-case-1",
            "user_id": "U-1001",
            "disable_llm_extraction": True,
            "mcp_client": fake,
            "max_submit_retries": 1,
        }
    }
    req_id = await _prepare_confirming(graph, cfg)
    fake.calls.clear()

    r2 = await graph.ainvoke({"messages": [HumanMessage(content="确认")]}, config=cfg)
    reply = r2["messages"][-1].content
    print(f"\n[分支 1：超时但已建单]\n{reply}")

    tool_seq = [name for name, _ in fake.calls]
    assert tool_seq == ["create_aftersales_ticket", "get_ticket_by_request_id"], tool_seq
    assert r2["stage"] == "submitted"
    assert r2["recovery_action"] == "RECOVERED_BY_LOOKUP"
    assert r2["request_id"] == req_id
    assert r2["submitted_ticket"]["requestId"] == req_id
    assert "反查确认已建单" in reply
    assert "未发起重复写请求" in reply
    print("[PASS] 分支 1 通过：超时后反查命中，POST 仅 1 次，直接恢复成功")


async def test_2_timeout_then_not_found_then_retry_same_request_id_succeeds() -> None:
    """分支 2：POST 超时 → GET 未查到 → 使用完全相同的 request_id 重试 POST 并成功。"""
    fake = FaultInjectingMcpClient(
        create_outcomes=["TIMEOUT", "OK"],
        lookup_outcomes=["NOT_FOUND"],
    )
    graph = build_aftersales_graph().compile(checkpointer=MemorySaver())
    cfg = {
        "configurable": {
            "thread_id": "d11-case-2",
            "user_id": "U-1001",
            "disable_llm_extraction": True,
            "mcp_client": fake,
            "max_submit_retries": 1,
        }
    }
    req_id = await _prepare_confirming(graph, cfg)
    fake.calls.clear()

    r2 = await graph.ainvoke({"messages": [HumanMessage(content="确认")]}, config=cfg)
    reply = r2["messages"][-1].content
    print(f"\n[分支 2：超时且暂未查到 → 同键重试成功]\n{reply}")

    tool_seq = [name for name, _ in fake.calls]
    assert tool_seq == [
        "create_aftersales_ticket",
        "get_ticket_by_request_id",
        "create_aftersales_ticket",
    ], tool_seq
    create_calls = [args for name, args in fake.calls if name == "create_aftersales_ticket"]
    assert create_calls[0]["request_id"] == req_id
    assert create_calls[1]["request_id"] == req_id  # 严格复用同一个 request_id！
    assert r2["stage"] == "submitted"
    assert r2["retry_count"] == 1
    assert r2["recovery_action"] == "RETRY_SAME_REQUEST_ID"
    assert "第 1 次安全重试成功" in reply
    print("[PASS] 分支 2 通过：反查未找到后携同一 request_id 重试成功")


async def test_3_timeout_retry_exhausted_stops_safely() -> None:
    """分支 3：持续超时且反查不到 → 达到 max_retries=1 后停手，锁定原 request_id。"""
    fake = FaultInjectingMcpClient(
        create_outcomes=["TIMEOUT", "TIMEOUT"],
        lookup_outcomes=["NOT_FOUND", "NOT_FOUND"],
    )
    graph = build_aftersales_graph().compile(checkpointer=MemorySaver())
    cfg = {
        "configurable": {
            "thread_id": "d11-case-3",
            "user_id": "U-1001",
            "disable_llm_extraction": True,
            "mcp_client": fake,
            "max_submit_retries": 1,
        }
    }
    req_id = await _prepare_confirming(graph, cfg)
    fake.calls.clear()

    r2 = await graph.ainvoke({"messages": [HumanMessage(content="确认")]}, config=cfg)
    reply = r2["messages"][-1].content
    print(f"\n[分支 3：重试上限耗尽]\n{reply}")

    create_calls = [args for name, args in fake.calls if name == "create_aftersales_ticket"]
    assert len(create_calls) == 2  # 1 次首次提交 + 1 次重试，绝不死循环
    assert r2["stage"] == "submit_uncertain"
    assert r2["recovery_action"] == "RETRY_EXHAUSTED"
    assert r2["request_id"] == req_id  # 严格锁定原 request_id
    assert r2.get("user_confirmed") is None
    assert "暂未查到工单" in reply
    assert "1/1" in reply
    assert "请勿更换单号" in reply
    print("[PASS] 分支 3 通过：达到重试上限后安全停机，锁定原 request_id")


async def test_4_timeout_and_lookup_also_fails_no_blind_retry() -> None:
    """分支 4：提交超时且反查本身也超时 → 绝不盲目重试 POST。"""
    fake = FaultInjectingMcpClient(
        create_outcomes=["TIMEOUT"],
        lookup_outcomes=["TIMEOUT"],
    )
    graph = build_aftersales_graph().compile(checkpointer=MemorySaver())
    cfg = {
        "configurable": {
            "thread_id": "d11-case-4",
            "user_id": "U-1001",
            "disable_llm_extraction": True,
            "mcp_client": fake,
            "max_submit_retries": 2,
        }
    }
    req_id = await _prepare_confirming(graph, cfg)
    fake.calls.clear()

    r2 = await graph.ainvoke({"messages": [HumanMessage(content="确认")]}, config=cfg)
    reply = r2["messages"][-1].content
    tool_seq = [name for name, _ in fake.calls]
    assert tool_seq == ["create_aftersales_ticket", "get_ticket_by_request_id"], tool_seq
    assert r2["stage"] == "submit_uncertain"
    assert r2["recovery_action"] == "LOOKUP_FAILED"
    assert r2["request_id"] == req_id
    assert "无法确认后端是否已建单" in reply
    print("[PASS] 分支 4 通过：反查本身超时时绝不盲目 POST 重试")


async def test_5_resume_from_submit_uncertain_looks_up_first() -> None:
    """分支 5：用户处于 submit_uncertain 时再次回复“确认” → 优先 GET 反查而非直接 POST。"""
    fake = FaultInjectingMcpClient(
        create_outcomes=["TIMEOUT"],
        lookup_outcomes=["TIMEOUT", "FOUND"],
    )
    graph = build_aftersales_graph().compile(checkpointer=MemorySaver())
    cfg = {
        "configurable": {
            "thread_id": "d11-case-5",
            "user_id": "U-1001",
            "disable_llm_extraction": True,
            "mcp_client": fake,
            "max_submit_retries": 1,
        }
    }
    req_id = await _prepare_confirming(graph, cfg)
    r2 = await graph.ainvoke({"messages": [HumanMessage(content="确认")]}, config=cfg)
    assert r2["stage"] == "submit_uncertain"
    assert r2["request_id"] == req_id

    # 下一轮用户回复“确认”恢复：第一步必须是 get_ticket_by_request_id！
    fake.calls.clear()
    r3 = await graph.ainvoke({"messages": [HumanMessage(content="确认")]}, config=cfg)
    tool_seq = [name for name, _ in fake.calls]
    assert tool_seq == ["get_ticket_by_request_id"], tool_seq
    assert fake.calls[0][1]["request_id"] == req_id
    assert r3["stage"] == "submitted"
    assert r3["recovery_action"] == "RECOVERED_BY_LOOKUP"
    print("[PASS] 分支 5 通过：submit_uncertain 恢复时优先反查，命中即完结，0 次多余 POST")


async def _main() -> None:
    await test_1_timeout_then_lookup_finds_existing_ticket()
    await test_2_timeout_then_not_found_then_retry_same_request_id_succeeds()
    await test_3_timeout_retry_exhausted_stops_safely()
    await test_4_timeout_and_lookup_also_fails_no_blind_retry()
    await test_5_resume_from_submit_uncertain_looks_up_first()
    print("\n[ALL PASS] 第 11 天提交超时恢复 5 大分支全部验收通过！")


if __name__ == "__main__":
    asyncio.run(_main())
