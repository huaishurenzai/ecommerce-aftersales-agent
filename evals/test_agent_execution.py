"""Offline graph, permissions, timeouts and independent query tests."""
import asyncio
from unittest.mock import AsyncMock

import pytest
import test_diagnosis
import test_refund_api
import test_conversation_context
import test_cross_order_resume
import test_inquiry
from runner import load_cases, run_case, REPO_ROOT, SandboxBackend, HumanMessage, build_aftersales_graph
from refund_api import ScopedTools
from agents.aftersales_agent.execution import NODE, TurnBudget, invoke_model


@pytest.mark.parametrize("suite", [test_diagnosis, test_refund_api, test_conversation_context, test_cross_order_resume, test_inquiry])
def test_flows(suite):
    asyncio.run(suite.main())


@pytest.mark.parametrize("kind", ["model", "tool"])
@pytest.mark.parametrize("timeout", [True, False])
def test_budget(kind, timeout):
    async def run():
        mock = AsyncMock(return_value=True)
        budget = TurnBudget(models=1, tools=1, seconds=-1 if timeout else 1)
        if not timeout:
            assert await budget.call(kind, mock)
        with pytest.raises(TimeoutError):
            await budget.call(kind, mock)
        assert mock.await_count == int(not timeout)
        assert budget.events[-1]["status"] == ("deadline" if timeout else "limit")
    asyncio.run(run())


def test_timeout_in_flight():
    async def run():
        budget = TurnBudget(seconds=0.05)
        with pytest.raises(TimeoutError):
            await budget.call("tool", asyncio.sleep, 5)
        assert budget.events[0]["status"] == "TimeoutError"
    asyncio.run(run())


def test_model_failure_counts():
    async def run():
        model = AsyncMock()
        model.ainvoke.side_effect = ValueError("private")
        budget = TurnBudget(models=1)
        config = {"configurable": {"turn_budget": budget}}
        with pytest.raises(ValueError):
            await invoke_model(model, [], config=config)
        with pytest.raises(TimeoutError):
            await invoke_model(model, [], config=config)
        assert model.ainvoke.await_count == 1
        assert "private" not in str(budget.events)
    asyncio.run(run())


ALLOWED = {
    "list_user_orders": {"lookup_order_and_item"},
    "get_order_detail": {"lookup_order_and_item", "order_inquiry"},
    "get_order_refund_history": {"lookup_order_and_item", "order_inquiry"},
    "get_refund_diagnosis": {"order_inquiry"},
    "get_partial_refund_rules": {"policy_inquiry", "handle_confirmation"},
    "create_aftersales_ticket": {"submit_ticket"},
    "get_ticket_by_request_id": {"recover_submit"},
}
TOOLS = sorted(ALLOWED)
NODES = sorted(set.union(*ALLOWED.values()) | {"route_turn", "extract_slots", "merge_inquiry",
                                               "ask_clarification", "remember_turn"})


@pytest.mark.parametrize("node", NODES)
@pytest.mark.parametrize("tool", TOOLS)
def test_node_permissions(node, tool):
    async def run():
        backend = AsyncMock()
        backend.call_tool.return_value = {"ok": True, "status": "ok"}
        args = dict(user_id="U-1001", request_id="req", order_id="A", order_item_id="B",
                    quantity=1, reason_code="WRONG_ITEM")
        client = ScopedTools(backend, "U-1001", "trace", args, budget=TurnBudget())
        token = NODE.set(node)
        try:
            allowed = node in ALLOWED[tool]
            if allowed:
                await client.call_tool(tool, args)
            else:
                with pytest.raises(test_refund_api.api.HTTPException) as error:
                    await client.call_tool(tool, args)
                assert error.value.status_code == 403
            assert backend.call_tool.await_count == int(allowed)
        finally:
            NODE.reset(token)
    asyncio.run(run())


@pytest.mark.parametrize("fault", ["none", "get_partial_refund_rules", "get_order_detail"])
def test_concurrent_branch_isolation(fault):
    async def run():
        both = asyncio.Event()
        seen = set()
        backend = SandboxBackend()
        original = backend.call_tool

        async def invoke(name, args):
            if name in ("get_partial_refund_rules", "get_order_detail"):
                seen.add(name)
                if len(seen) == 2:
                    both.set()
                await asyncio.wait_for(both.wait(), 2)
                if name == fault:
                    raise TimeoutError()
            return await original(name, args)

        backend.call_tool = invoke
        budget = TurnBudget()
        client = ScopedTools(backend, "U-1001", "trace", budget=budget)
        graph = build_aftersales_graph().compile()
        assert set(graph.nodes) - {"__start__"} == set(NODES)
        opts = dict(turn_budget=budget, user_id="U-1001", mcp_client=client, disable_llm_extraction=True)
        result = await graph.ainvoke({"messages": [HumanMessage(content=
            "ORD-20261202-002 之前退了多少，还能退多少？退款规则是什么？")]}, {"configurable": opts})
        reply = result["messages"][-1].content
        assert both.is_set()
        assert ("15 天" in reply) == (fault != "get_partial_refund_rules")
        assert ("剩余可退 ¥80.00" in reply) == (fault != "get_order_detail")
        assert sum(e["node"] == "merge_inquiry" for e in budget.events) == 1
        assert len(client.events) == 3
        assert "ORD-" not in str(budget.events)
    asyncio.run(run())


@pytest.mark.parametrize("case", load_cases([REPO_ROOT / "evals/cases/core.json"]), ids=lambda c: c["id"])
def test_ticket_cases(case):
    result = asyncio.run(run_case(case))
    assert result.passed, result.error or result.failed_checks


def test_long_conversation():
    import runpy
    from unittest.mock import patch
    with patch("sys.argv", ["test_p0.py"]):
        runpy.run_path(str(REPO_ROOT / "evals/test_p0.py"), run_name="__main__")


def test_exhaustion_does_not_retry_write():
    async def run():
        from langgraph.checkpoint.memory import MemorySaver

        backend = SandboxBackend()
        graph = build_aftersales_graph().compile(checkpointer=MemorySaver())

        async def send(text, budget, approved=None):
            client = ScopedTools(backend, "U-1001", "trace", approved, budget=budget)
            opts = dict(thread_id="limit", user_id="U-1001", turn_budget=budget,
                        mcp_client=client, disable_llm_extraction=True)
            return await graph.ainvoke({"messages": [HumanMessage(content=text)]},
                                       {"configurable": opts})

        draft = await send(test_refund_api.START, TurnBudget())
        exhausted = TurnBudget(tools=0)
        unknown = await send("确认", exhausted, draft)
        assert unknown["stage"] == "submit_uncertain"
        assert unknown["request_id"] == draft["request_id"]
        assert not any(e["tool"] == "create_aftersales_ticket" for e in backend.tool_trace)
        assert exhausted.count["tool"] == 0
        recovered = await send("确认", TurnBudget(), draft)
        assert recovered["stage"] == "submitted"
        assert [e["tool"] for e in backend.tool_trace[-2:]] == [
            "get_ticket_by_request_id", "create_aftersales_ticket"]
        assert recovered["request_id"] == draft["request_id"]
    asyncio.run(run())
