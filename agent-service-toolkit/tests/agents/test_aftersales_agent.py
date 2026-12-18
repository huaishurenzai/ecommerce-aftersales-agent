"""第 7 天验收测试：售后 Agent 多轮状态记忆、商品歧义追问与确认状态保存。"""

import asyncio
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import MemorySaver

try:
    import pytest
except ImportError:  # 允许在未安装 pytest 的环境下直接用 python 运行本验收脚本
    class _DummyMark:
        @staticmethod
        def asyncio(fn):
            return fn

    class _DummyPytest:
        mark = _DummyMark()

    pytest = _DummyPytest()  # type: ignore[assignment]

from agents.aftersales_agent.aftersales_agent import build_aftersales_graph
from agents.agents import get_agent, get_all_agent_info


def _make_graph():
    # 使用 LangGraph Checkpointer 模拟与 FastAPI SQLite 相同的跨轮状态持久化
    return build_aftersales_graph().compile(checkpointer=MemorySaver())


def _config(thread_id: str, user_id: str = "U-1001") -> dict:
    return {
        "configurable": {
            "thread_id": thread_id,
            "user_id": user_id,
            "disable_llm_extraction": True,
            "use_mock_tools": True,
        }
    }


@pytest.mark.asyncio
async def test_multi_turn_order_then_item_and_confirm():
    """验收 1：用户分两轮补充订单和商品信息，Agent 记住上一轮并继续同一笔申请。"""
    graph = _make_graph()
    cfg = _config("thread-multi-turn-1")

    # 第 1 轮：只提供订单号
    r1 = await graph.ainvoke(
        {"messages": [HumanMessage(content="我要申请部分退款，订单号是 ORD-20261201-001")]},
        config=cfg,
    )
    assert r1["order_id"] == "ORD-20261201-001"
    assert r1.get("order_item_id") is None
    assert r1["stage"] == "clarifying"
    assert "保温杯（白色 500ml）" in r1["messages"][-1].content
    assert "杯刷" in r1["messages"][-1].content

    # 第 2 轮：只补充商品、数量和原因（不再重复订单号）
    r2 = await graph.ainvoke(
        {"messages": [HumanMessage(content="退杯刷 1 件，寄错了")]},
        config=cfg,
    )
    assert r2["order_id"] == "ORD-20261201-001"  # 保留了第 1 轮的订单号
    assert r2["order_item_id"] == "ITEM-001-C"
    assert r2["product_name"] == "杯刷"
    assert r2["quantity"] == 1
    assert r2["reason_code"] == "WRONG_ITEM"
    assert r2.get("user_confirmed") is None
    assert r2["stage"] == "confirming"
    assert r2.get("request_id") and r2["request_id"].startswith("req-")
    saved_req_id = r2["request_id"]
    assert "请核对以下部分退款申请信息" in r2["messages"][-1].content

    # 第 3 轮：用户确认，使用同一 request_id 完成提交
    r3 = await graph.ainvoke(
        {"messages": [HumanMessage(content="确认")]},
        config=cfg,
    )
    assert r3["user_confirmed"] is True
    assert r3["request_id"] == saved_req_id
    assert r3["stage"] == "submitted"
    assert r3["submitted_ticket"]["requestId"] == saved_req_id
    assert "售后工单已提交成功" in r3["messages"][-1].content


@pytest.mark.asyncio
async def test_ambiguous_item_triggers_clarification_then_resolves():
    """验收 2：订单中有两款保温杯，用户只说“保温杯”时 Agent 主动追问，下一轮消歧。"""
    graph = _make_graph()
    cfg = _config("thread-ambiguity-1")

    # 第 1 轮：信息有歧义（白色保温杯 vs 黑色保温杯）
    r1 = await graph.ainvoke(
        {"messages": [HumanMessage(content="订单 ORD-20261201-001 的保温杯寄错了一件")]},
        config=cfg,
    )
    assert r1["order_id"] == "ORD-20261201-001"
    assert r1.get("order_item_id") is None
    assert len(r1["candidate_items"]) == 2
    assert r1["quantity"] == 1
    assert r1["reason_code"] == "WRONG_ITEM"
    assert r1["stage"] == "clarifying"
    reply1 = r1["messages"][-1].content
    assert "白色" in reply1 and "黑色" in reply1

    # 第 2 轮：用户澄清颜色，直接进入确认阶段（保留了上一轮的数量和原因）
    r2 = await graph.ainvoke(
        {"messages": [HumanMessage(content="白色的")]},
        config=cfg,
    )
    assert r2["order_item_id"] == "ITEM-001-A"
    assert r2["product_name"] == "保温杯（白色 500ml）"
    assert r2["quantity"] == 1
    assert r2["reason_code"] == "WRONG_ITEM"
    assert r2["candidate_items"] == []
    assert r2["stage"] == "confirming"

    # 第 3 轮：用户取消，确认结果保存为 False
    r3 = await graph.ainvoke(
        {"messages": [HumanMessage(content="取消")]},
        config=cfg,
    )
    assert r3["user_confirmed"] is False
    assert r3["stage"] == "cancelled"


@pytest.mark.asyncio
async def test_quota_exceeded_prompts_reentry():
    """边界测试：申请数量超过剩余可退数量时，追问重新确认数量。"""
    graph = _make_graph()
    cfg = _config("thread-quota-1")

    # ORD-20261202-002 的纯棉 T 恤原买 2 件已退 1 件，仅剩 1 件可退
    r1 = await graph.ainvoke(
        {"messages": [HumanMessage(content="订单 ORD-20261202-002 的纯棉 T 恤我要退 2 件，不想要了")]},
        config=cfg,
    )
    assert r1["order_item_id"] == "ITEM-002-A"
    assert r1.get("quantity") is None
    assert "最多还可退 1 件" in r1["messages"][-1].content

    r2 = await graph.ainvoke(
        {"messages": [HumanMessage(content="那退 1 件吧")]},
        config=cfg,
    )
    assert r2["quantity"] == 1
    assert r2["stage"] == "confirming"


def test_aftersales_agent_registered_in_toolkit():
    """验证 aftersales-agent 已注册到脚手架注册表中。"""
    keys = [info.key for info in get_all_agent_info()]
    assert "aftersales-agent" in keys
    assert get_agent("aftersales-agent") is not None


async def _run_cli_verification() -> None:
    test_aftersales_agent_registered_in_toolkit()
    print("[PASS] 脚手架注册校验通过（aftersales-agent 已注册）")

    await test_multi_turn_order_then_item_and_confirm()
    print("[PASS] 验收 1 通过：分两轮补充订单与商品 + 确认状态保存")

    await test_ambiguous_item_triggers_clarification_then_resolves()
    print("[PASS] 验收 2 通过：商品歧义追问 + 下一轮消歧 + 取消状态保存")

    await test_quota_exceeded_prompts_reentry()
    print("[PASS] 验收 3 通过：超额数量拦截 + 重新输入恢复")

    # 打印一段完整的多轮对话示例，方便直观查看每轮 State 变化
    graph = _make_graph()
    cfg = _config("demo-ambiguity-trace")
    print("\n--- 多轮对话与 State 变化演示（歧义追问场景） ---")
    for idx, user_msg in enumerate(
        ["订单 ORD-20261201-001 的保温杯寄错了一件", "白色的", "确认"], start=1
    ):
        res = await graph.ainvoke({"messages": [HumanMessage(content=user_msg)]}, config=cfg)
        print(f"\n[第 {idx} 轮] 用户：{user_msg}")
        print(f"[第 {idx} 轮] Agent：\n{res['messages'][-1].content}")
        print(
            f"[第 {idx} 轮] State 快照：order_id={res.get('order_id')}, "
            f"order_item_id={res.get('order_item_id')}, product_name={res.get('product_name')}, "
            f"quantity={res.get('quantity')}, reason_code={res.get('reason_code')}, "
            f"user_confirmed={res.get('user_confirmed')}, stage={res.get('stage')}"
        )


if __name__ == "__main__":
    asyncio.run(_run_cli_verification())
