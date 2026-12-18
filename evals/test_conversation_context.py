"""Check conversation edits, interruption and restoration using SQLite checkpoints."""
import asyncio
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from runner import SandboxBackend, HumanMessage, build_aftersales_graph
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

ROOT = Path(__file__).resolve().parents[1]
START = "订单 ORD-20261201-001 的杯刷退 1 件，寄错了"


async def main():
    local = ROOT / ".local"
    local.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=local) as directory:
        path = str(Path(directory) / "sessions.sqlite")
        backend = SandboxBackend()
        # Each turn reopens SQLite and rebuilds the graph, including after a pause.
        async def send(text, thread="a", user="U-1001"):
            async with AsyncSqliteSaver.from_conn_string(path) as saver:
                graph = build_aftersales_graph().compile(checkpointer=saver)
                opts = dict(thread_id=thread, user_id=user, mcp_client=backend,
                            disable_llm_extraction=True)
                return await graph.ainvoke({"messages": [HumanMessage(content=text)]},
                                           {"configurable": opts})

        a = await send(START)
        assert a["stage"] == "confirming" and a["request_id"]
        b = await send("先暂停")
        assert b["paused"] and b["request_id"] == a["request_id"]
        assert (await send("继续申请", "b")).get("request_id") is None
        b = await send("查 ORD-20261202-002 的退款记录")
        assert "80.00" in b["messages"][-1].content and b["order_id"] == a["order_id"]
        assert backend.tool_trace[-1]["tool"] == "get_order_refund_history"
        b = await send("退货的售后规则是什么")
        assert "15 天" in b["messages"][-1].content and b["paused"]
        b = await send("确认")
        assert b["stage"] == "confirming" and b["request_id"] == a["request_id"]
        assert not backend.get_snapshot(a["order_id"])["new_tickets"]
        print("PASS SQLite reopen, independent thread, rules, history and resume")
        b = await send("确认，数量改成两件")
        assert b["quantity"] == 2 and b["stage"] == "confirming" and b["request_id"] != a["request_id"]
        c = await send("不是寄错了，而是质量有问题")
        assert c["reason_code"] == "QUALITY_ISSUE" and c["request_id"] != b["request_id"]
        d = await send("不要杯刷，改退白色保温杯")
        assert d["order_item_id"] == "ITEM-001-A" and d["request_id"] != c["request_id"]
        e = await send("改成 0 件")
        assert not e["quantity"] and not e["request_id"]
        e = await send("1")
        assert e["quantity"] == 1 and e["stage"] == "confirming"
        f = await send("换成订单ORD-20261202-002")
        assert f["order_id"] == "ORD-20261202-002"
        assert not any(f.get(k) for k in ("order_item_id", "product_query", "request_id", "reason_code", "quantity"))
        print("PASS edits, negation, invalid quantity, request rotation and order change")
        f = await send("取消")
        assert f["stage"] == "cancelled" and f["user_confirmed"] is False
        assert (await send("确认"))["stage"] == "cancelled"
        await send("查一下历史退款", "c")
        h = await send("ORD-20261202-002", "c")
        assert "80.00" in h["messages"][-1].content and not h.get("order_id")
        await send(START, "d")
        d = await send("取消这笔退款申请", "d")
        assert d["stage"] == "cancelled" and not d["request_id"] and not d["order_item_id"]
        assert not any(r["tool"] == "create_aftersales_ticket" for r in backend.tool_trace)
        print("PASS cancellation, no stale confirmation and history follow-up")
        await send(START, "e")
        try:
            await send("确认", "e", "U-2002")
        except ValueError as exc:
            assert "其他业务用户" in str(exc)
        else:
            raise AssertionError("unexpected account switch")
        print("PASS different business account rejected")
        backend = SandboxBackend(faults={"create_outcomes": ["TIMEOUT_AFTER_COMMIT"],
                                         "lookup_outcomes": ["TIMEOUT"]})
        a = await send(START, "recovery")
        assert (await send("确认", "recovery"))["stage"] == "submit_uncertain"
        for command in ("取消", "改成两件", "重新申请"):
            b = await send(command, "recovery")
            assert b["request_id"] == a["request_id"] and b["stage"] == "submit_uncertain"
        assert (await send("确认", "recovery"))["stage"] == "submitted"
        assert sum(r["tool"] == "create_aftersales_ticket" for r in backend.tool_trace) == 1
        print("PASS uncertain result, original request lookup and no duplicate creation")


if __name__ == "__main__":
    asyncio.run(main())
