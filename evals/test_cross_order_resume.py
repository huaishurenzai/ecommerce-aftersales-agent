"""Exercise Redis session restoration across independent order inquiries."""
import asyncio
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory

from runner import SandboxBackend, HumanMessage, build_aftersales_graph
from refund_checkpoint import RedisSaver

ROOT = Path(__file__).resolve().parents[1]
A = "ORD-20261201-001"
FIELDS = ("order_id", "order_item_id", "quantity", "reason_code", "request_id")


async def main():
    local = ROOT / ".local"
    local.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=local) as tmp:
        path = str(Path(tmp)/"sessions.redis")
        async def send(text):
            async with RedisSaver.from_conn_string(path) as saver:
                graph = build_aftersales_graph().compile(checkpointer=saver)
                return await graph.ainvoke({"messages":[HumanMessage(content=text)]},
                                           {"configurable":opts})

        cases = product([("杯刷", "ITEM-001-C"), ("白色保温杯", "ITEM-001-A")],
                        ["ORD-20261202-002", "ORD-20261203-003"],
                        ["退款记录", "还能退多少", "退款记录和剩余可退金额"], [1, 2])
        for count, ((name, item), other, query, quantity) in enumerate(cases, 1):
            backend = SandboxBackend()
            opts = dict(thread_id=str(count), user_id="U-1001", mcp_client=backend, disable_llm_extraction=True)
            draft = await send(f"订单 {A} 的{name}退 {quantity} 件，寄错了")
            assert draft["stage"] == "confirming" and draft["request_id"], (count,draft["stage"])
            assert draft["order_item_id"] == item and draft["quantity"] == quantity
            backend.tool_trace.clear()
            paused = await send(f"查一下 {other} 的{query}")
            assert paused["paused"] and paused["inquiry_order"] == other
            calls = [t["arguments"].get("order_id") for t in backend.tool_trace]
            assert calls and all(o == other for o in calls), (count,calls)
            resumed = await send("继续申请")
            assert resumed["stage"] == "confirming" and not resumed["paused"]
            assert all(draft[k] == resumed[k] == paused[k] for k in FIELDS)
            edited = await send("改成两件" if quantity == 1 else "改成一件")
            assert edited["quantity"] == 3 - quantity and edited["order_id"] == A
            assert edited["request_id"] and edited["request_id"] != resumed["request_id"]
            assert not any(t["tool"] == "create_aftersales_ticket" for t in backend.tool_trace)
        assert count == 24
        print("PASS 24 Redis cross-order sessions, 24 preserved IDs, 24 changed IDs, no writes")


if __name__ == "__main__":
    asyncio.run(main())
