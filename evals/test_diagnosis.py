"""Check the diagnosis decisions and read-only LangGraph behavior."""
import asyncio
from unittest.mock import AsyncMock, patch

from runner import SandboxBackend, MemorySaver, build_aftersales_graph, HumanMessage
from agents.aftersales_agent.diagnosis import Snapshot, investigate
from agents.aftersales_agent import inquiry

A, B = "ORD-20261201-001", "ORD-20261202-002"


def check_decisions():
    cases = [
        ("PENDING_REVIEW", None, 0, "REVIEW"), ("REJECTED", None, 0, "REJECTED"),
        ("APPROVED", None, 0, "NO_TASK"), ("APPROVED", "READY", 0, "QUEUED"),
        ("APPROVED", "READY", 1, "RETRY"), ("APPROVED", "FAILED", 3, "FAILED"),
        ("REFUNDED", "DONE", 0, "RECORDED"), ("REFUNDED", None, 0, "RECORDED"),
        ("PENDING_REVIEW", "READY", 0, "INCONSISTENT"), ("APPROVED", "DONE", 0, "INCONSISTENT"),
    ]
    for status, task, failures, code in cases:
        snapshot = Snapshot(userId="U-1001", orderId=A, paidAmountCents=2000,
                            reservedAmountCents=1500 if status in ("APPROVED", "PENDING_REVIEW") else 0,
                            refundedAmountCents=1500 if status == "REFUNDED" else 0,
                            tickets=[dict(ticketId="TKT-A", status=status, taskState=task, failures=failures,
                                          refundAmountCents=1500, reviewReason="R2_SENSITIVE_REASON")])
        result = investigate(snapshot)[0]
        assert result["code"] == code
        if code == "REVIEW":
            assert "质量" in result["message"]
        snapshot.tickets *= 2
        assert investigate(snapshot)[0]["code"] == "MISMATCH"
    print("PASS 10 state combinations and duplicate-record rejection")


async def main():
    check_decisions()
    backend = SandboxBackend()
    graph = build_aftersales_graph().compile(checkpointer=MemorySaver())

    async def ask(text, thread="demo", model=False):
        opts = dict(thread_id=thread, user_id="U-1001", mcp_client=backend, disable_llm_extraction=not model)
        return await graph.ainvoke({"messages": [HumanMessage(content=text)]}, {"configurable": opts})

    draft = await ask(f"{A} 杯刷退一件，寄错了")
    state = await ask(f"{B} 退款为什么没到账，还能退多少？")
    assert "¥80.00" in state["messages"][-1].content
    assert [row["code"] for row in state["last_inquiry"]["diagnosis"]] == ["RECORDED"] * 2
    focused = await ask("只看 TKT-SEED-0002")
    assert len(focused["last_inquiry"]["diagnosis"]) == 1
    assert "TKT-SEED-0001" not in focused["messages"][-1].content
    unknown = await ask("TKT-UNKNOWN")
    assert unknown["last_inquiry"]["diagnosis"][0]["code"] == "NOT_FOUND"
    resumed = await ask("继续申请")
    assert resumed["order_id"] == A and resumed["request_id"] == draft["request_id"]
    assert not (await ask("退款卡住了", "missing")).get("inquiry_order")
    assert (await ask(A, "missing"))["last_inquiry"]["diagnosis"][0]["code"] == "NO_TICKET"
    denied = await ask("ORD-20261204-004 退款异常")
    assert "归属" in denied["messages"][-1].content and not denied.get("inquiry_order")
    with patch.object(inquiry, "classify", new=AsyncMock(return_value=["diagnosis"])):
        assert (await ask(f"{B} 查一下这单是什么情况", "route", True))["last_inquiry"]["diagnosis"]
    with patch.object(backend, "call_tool", new=AsyncMock(side_effect=TimeoutError())):
        failed = await ask(f"{A} 退款没到账")
        assert "暂时无法核实" in failed["messages"][-1].content
    assert not any(r["tool"] == "create_aftersales_ticket" for r in backend.tool_trace)
    print("PASS follow-up, order isolation, resumption, model routing, denial, timeout and no writes")


if __name__ == "__main__":
    asyncio.run(main())
