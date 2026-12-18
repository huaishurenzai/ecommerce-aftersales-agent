"""Verify the read-only conversation through MCP stdio with the seeded Java service."""
import asyncio
import sys

from runner import HumanMessage, build_aftersales_graph
from langgraph.checkpoint.memory import MemorySaver
from mcp_server.mcp_client import AftersalesMcpClient


async def main(port: int):
    client = AftersalesMcpClient(java_base_url=f"http://127.0.0.1:{port}", timeout_seconds=5)
    graph = build_aftersales_graph().compile(checkpointer=MemorySaver())
    config = {"configurable": {"thread_id": "mcp-inquiry", "user_id": "U-1001",
                               "disable_llm_extraction": True, "mcp_client": client}}

    async def ask(text):
        return await graph.ainvoke({"messages": [HumanMessage(content=text)]}, config)

    try:
        await client.warmup()
        draft = await ask("订单 ORD-20261201-001 的杯刷退一件，寄错了")
        assert draft["stage"] == "confirming"
        state = await ask("查 ORD-20261202-002 的退款记录、剩余额度和售后政策。")
        answer = state["messages"][-1].content
        print(answer)
        assert state["last_inquiry"]["checks"]["balance"] == "verified"
        assert all(part in answer for part in ("已退 ¥110.00", "剩余可退 ¥80.00", "15 天", "TKT-20261205"))
        denied = await ask("查 ORD-20261204-004 的剩余额度")
        assert "归属" in denied["messages"][-1].content
        resumed = await ask("继续申请")
        assert resumed["request_id"] == draft["request_id"]
        assert resumed["order_id"] == "ORD-20261201-001" and resumed["stage"] == "confirming"
        print("PASS MCP stdio, Java, MySQL, read isolation and resume")
    finally:
        client.close()


if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1])))
