"""Regression checks for read-only plans, order isolation and reconciliation."""
import asyncio
from unittest.mock import AsyncMock, patch

from runner import HumanMessage, SandboxBackend, build_aftersales_graph
from langgraph.checkpoint.memory import MemorySaver
from agents.aftersales_agent import inquiry

A = "ORD-20261201-001"
B = "ORD-20261202-002"
C = "ORD-20261204-004"


class Backend(SandboxBackend):
    fault = ""

    async def call_tool(self, name, args):
        result = await super().call_tool(name, args)
        if name == "get_order_refund_history":
            if self.fault == "timeout":
                raise TimeoutError()
            if self.fault == "duplicate":
                result["data"]["tickets"] *= 2
            if self.fault == "other":
                result["data"]["orderId"] = C
        return result


async def main():
    backend = Backend()
    graph = build_aftersales_graph().compile(checkpointer=MemorySaver())
    opts = dict(user_id="U-1001", mcp_client=backend, disable_llm_extraction=True)

    async def ask(text, thread="test"):
        backend.tool_trace.clear()
        state = await graph.ainvoke({"messages": [HumanMessage(content=text)]},
                                    {"configurable": dict(opts, thread_id=thread)})
        calls = [r["tool"] for r in backend.tool_trace]
        assert "create_aftersales_ticket" not in calls
        return state, state["messages"][-1].content, calls

    state, reply, tools = await ask("签收超过一周会转人工吗？", "policy")
    assert tools == ["get_partial_refund_rules"] and "7 天" in reply
    assert "age" in [ref["id"] for ref in state["last_inquiry"]["citations"]]
    state, reply, tools = await ask("收到货十天了，是不是得等人工看？", "policy")
    assert "7 天" in reply and "15 天" in reply and tools == ["get_partial_refund_rules"]
    state, reply, tools = await ask("退货运费谁出？", "policy")
    assert "人工客服" in reply and state["last_inquiry"]["citations"] == []
    with patch.object(inquiry, "get_model") as get_model:
        model = get_model.return_value.with_config.return_value
        model.ainvoke = AsyncMock(return_value=HumanMessage(content='{"ids":[99]}'))
        _, refs, mode = await inquiry.answer_policy("签收后几天内能退", {"aftersalesWindowDays": 15}, {})
        assert not refs and mode == "fallback"
        from policy_eval import RULES
        model.ainvoke = AsyncMock(return_value=HumanMessage(content='{"ids":[1]}'))
        for opts_pool, expected_mode in [({"policy_pool": "all"}, "directory"), ({"policy_pool": "filtered"}, "model")]:
            _, refs, mode = await inquiry.answer_policy("签收后几天内能退", RULES, {"configurable": opts_pool})
            prompt = model.ainvoke.await_args.args[0][0].content
            assert mode == expected_mode and refs, mode
            assert ("8. " in prompt) == (mode == "directory")
        manual = ["faq-21-02", "faq-21-03", "faq-21-04"]
        with patch.object(inquiry.policy_rag, "candidates", return_value=manual):
            model.ainvoke = AsyncMock(return_value=HumanMessage(content='{"ids":[1]}'))
            answer, refs, mode = await inquiry.answer_policy("六楼没有电梯怎么办", RULES, {})
            assert mode == "model" and refs[0]["id"] == manual[0]
            assert inquiry.policy_rag.DOCS[manual[0]]["text"] in answer
            model.ainvoke = AsyncMock(return_value=HumanMessage(content='{"ids":[4]}'))
            _, refs, mode = await inquiry.answer_policy("六楼没有电梯怎么办", RULES, {})
            assert not refs and mode == "fallback"
        with patch.object(inquiry.policy_rag, "candidates", return_value=["faq-18-02","faq-18-03","faq-05-10"]):
            _, refs, mode = await inquiry.answer_policy("退回的优惠券过期了", RULES, {})
            assert mode == "extractive" and refs[0]["id"] == "faq-18-03"
    print("PASS full and filtered policy, unsupported cost, invalid model citation")

    draft, _, _ = await ask(f"订单 {A} 的杯刷退一件，发错了")
    assert draft["stage"] == "confirming"
    state, reply, tools = await ask(f"{B} 之前退了多少，还能退多少？退款规则是什么？")
    assert sorted(tools) == ["get_order_detail", "get_order_refund_history", "get_partial_refund_rules"]
    assert tools.index("get_order_detail") < tools.index("get_order_refund_history")
    assert all(v in reply for v in ("¥190.00", "已退 ¥110.00", "剩余可退 ¥80.00", "15 天", "TKT-SEED"))
    assert state["paused"] and state["order_id"] == A and state["request_id"] == draft["request_id"]
    _, reply, _ = await ask("那这单的退款进度呢")
    assert B in reply and A not in reply
    resumed, _, _ = await ask("继续申请")
    assert resumed["order_id"] == A and resumed["request_id"] == draft["request_id"]
    assert resumed["stage"] == "confirming"
    print("PASS three intents, deduplication and draft isolation")

    _, reply, tools = await ask("之前退了多少钱？还能退多少？", "empty")
    assert not tools and "订单号" in reply
    _, reply, tools = await ask(B, "empty")
    assert "剩余可退 ¥80.00" in reply and len(tools) == 2
    _, reply, tools = await ask(f"{A} 和 {B} 还能退多少", "empty")
    assert "一个" in reply and not tools
    _, reply, tools = await ask(f"{C} 还能退多少，退款规则是什么")
    assert "归属" in reply and "15 天" in reply and "get_order_refund_history" not in tools
    print("PASS missing, ambiguous and unauthorized orders")

    for kind in ("timeout", "other", "duplicate"):
        backend.fault = kind
        state, reply, _ = await ask(f"{B} 还能退多少，人工审核条件是什么")
        assert "15 天" in reply and "剩余可退" not in reply
        assert state["last_inquiry"]["checks"]["balance"] in ("incomplete", "mismatch")
    backend.fault = ""
    print("PASS timeout, malformed history and inconsistent totals")

    opts["disable_llm_extraction"] = False
    with patch.object(inquiry, "get_model") as factory:
        mock = factory.return_value.with_config.return_value
        mock.ainvoke = AsyncMock(return_value=HumanMessage(content='{"intents":["create_aftersales_ticket"]}'))
        state, reply, tools = await ask(f"帮我看看{B}怎么回事？")
        assert not tools and state["last_inquiry"]["source"] == "fallback"
        mock.ainvoke = AsyncMock(return_value=HumanMessage(content='{"intents":["history","history"]}'))
        state, reply, tools = await ask(f"帮我看看{B}怎么回事？")
        assert tools == ["get_order_refund_history"] and B in reply
        assert B not in mock.ainvoke.await_args.args[0][-1].content
    print("PASS plan validation, masked order ID and read-only tools")


if __name__ == "__main__":
    asyncio.run(main())
