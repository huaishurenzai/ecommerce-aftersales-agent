"""Compare the routing of abnormal and routine after-sales questions."""
import asyncio
import csv
from unittest.mock import patch
from glm_benchmark import ROOT
from workflow_benchmark import agent, HumanMessage, MemorySaver, SandboxBackend
from agents.aftersales_agent import inquiry

CASES = [
    ("退款没到账，怎么回事？", True), ("帮我看看，审核都过了怎么钱还没回来？", True),
    ("钱一直没退，这是怎么了？", True), ("退款被拒了，怎么办？", True),
    ("查一下为什么我的申请卡在审核通过好几天了", True), ("帮我查退款失败的原因", True),
    ("为什么显示退完了，可是卡里没有这笔钱？", True), ("我申请了退款，为什么迟迟没有进展？", True),
    ("麻烦诊断一下退款异常", True), ("退款一直没动静，之前退了多少？", True),
    ("查询工单状态", False), ("我还能退几件？", False),
    ("麻烦查下以前办过哪些售后？", False), ("帮我看看余额", False),
    ("请问售后期限是多久？", False), ("需要审核吗？", False),
    ("为什么有的商品需要人工审核？", False), ("查一下能申请退款的钱有多少", False),
    ("退款政策是什么？", False), ("退款记录和剩余可退金额", False)
]


async def main():
    graph = agent.build_aftersales_graph().compile(checkpointer=MemorySaver())
    rows = []
    for i, (text, expected) in enumerate(CASES):
        backend = SandboxBackend()
        opts = dict(thread_id=str(i), user_id="U-1001", model="openai-compatible",
                    evaluation_mode=True, mcp_client=backend)
        with patch.object(inquiry, "classify", wraps=inquiry.classify) as classify:
            msg = HumanMessage(content="ORD-20261202-002，" + text)
            state = await graph.ainvoke({"messages": [msg]}, {"configurable": opts})
        tools = [r["tool"] for r in backend.tool_trace]
        assert "create_aftersales_ticket" not in tools
        called = "get_refund_diagnosis" in tools
        plan = state.get("last_inquiry") or {}
        assert plan.get("intents"), text
        if called:
            assert [r["code"] for r in plan["diagnosis"]] == ["RECORDED", "RECORDED"]
        rows.append(dict(question=text, expected=int(expected), diagnosed=int(called),
                         model_calls=classify.await_count, source=plan.get("source")))
    with (ROOT/"docs/diagnosis-routing.csv").open("w", encoding="utf8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0].keys(), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    print("correct", sum(r["expected"] == r["diagnosed"] for r in rows),
          "model calls", sum(r["model_calls"] for r in rows))


if __name__ == "__main__":
    asyncio.run(main())
