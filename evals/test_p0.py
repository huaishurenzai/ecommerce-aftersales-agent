"""Exercise bounded context, long SQLite conversations and reason corrections."""
import argparse
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
A = "ORD-20261201-001"
B = "ORD-20261202-002"
START = f"{A} 杯刷退一件，寄错了"


async def measure(state, turn, live):
    text = "外壳断成几块了"
    opts = dict(model="openai-compatible", evaluation_mode=True)
    usage = []
    assembled = []

    class Meter(AsyncCallbackHandler):
        async def on_llm_end(self, response, **kwargs):
            message = response.generations[0][0].message
            usage.append(message.usage_metadata["input_tokens"])

    def capture(*args):
        messages = context.model_messages(*args)
        assembled.append(messages)
        return messages

    with patch.object(agent, "model_messages", new=capture):
        if live:
            await agent._llm_extract_slots(text, state, {"configurable": opts, "callbacks": [Meter()]})
            assert len(usage) == 1 and 0 < usage[0] <= context.MAX_INPUT_UNITS
        else:
            with patch.object(agent, "get_model") as factory:
                model = factory.return_value.with_config.return_value.bind.return_value
                model.ainvoke = AsyncMock(return_value=HumanMessage(content="{}"))
                await agent._llm_extract_slots(text, state, {"configurable": opts})
    messages, = assembled
    units = context.input_units(messages)
    assert units <= context.MAX_INPUT_UNITS and messages[-1].content == text
    assert not any(k in messages[0].content for k in (A, B, "寄错了", "req-", "U-1001"))
    result = dict(turn=turn, units=units, input_tokens=usage[0] if usage else None)
    print(result, flush=True)
    return result


async def conversation(db, live):
    backend = SandboxBackend()
    metrics = []
    async def send(text, thread="long"):
        async with AsyncSqliteSaver.from_conn_string(db) as saver:
            graph = agent.build_aftersales_graph().compile(checkpointer=saver)
            opts = dict(thread_id=thread, user_id="U-1001", mcp_client=backend, disable_llm_extraction=True)
            return await graph.ainvoke({"messages": [HumanMessage(content=text)]}, {"configurable": opts})

    turns = [START, f"{B} 的退款记录和剩余额度"]
    turns += ["继续申请", "暂停", "售后规则", "继续申请", "改成两件", "暂停申请", "继续申请", "改成一件"] * 6
    for n, text in enumerate(turns, 1):
        state = await send(text)
        assert state["order_id"] == A and state["order_item_id"] == "ITEM-001-C"
        memory = state["conversation_memory"]
        assert len(memory["recent"]) == min(n, context.RECENT_TURNS)
        assert sum(memory.get("counts", {}).values()) + len(memory["recent"]) == n
        if n > 1:
            assert memory["order"] == B
        if n in (1, 10, 25, 50):
            metrics.append(await measure(state, n, live))

    assert state["quantity"] == 1 and state["reason_code"] == "WRONG_ITEM"
    assert all(k not in json.dumps(memory, ensure_ascii=False) for k in ("寄错了", "req-", "¥", "TKT-", "U-1001"))
    assert not (await send("再查一次", "other")).get("inquiry_order")
    recap = (await send("回顾对话"))["messages"][-1].content
    assert B in recap and A in recap and "较早" in recap
    assert "杯刷" in recap and "寄错商品" in recap and "1 件" in recap
    backend.tool_trace.clear()
    check = await send("再查一次")
    assert check["last_inquiry"]["source"] == "memory" and check["inquiry_order"] == B
    assert check["order_id"] == A and check["request_id"] == state["request_id"]
    assert [r["tool"] for r in backend.tool_trace] == ["get_order_detail", "get_order_refund_history"]
    assert all(r["arguments"]["order_id"] == B for r in backend.tool_trace)
    assert (await send("继续申请"))["stage"] == "confirming"
    assert (await send("上次查的订单还能退多少"))["inquiry_order"] == B
    await send("继续申请")
    backend.tool_trace.clear()
    wide = await send("确认" + "好" * 400 + "改成两件")
    assert wide["quantity"] == 1 and wide["paused"] and not backend.tool_trace
    assert (await send("确认"))["stage"] == "confirming"
    assert not backend.get_snapshot(A)["new_tickets"]
    assert (await send("确认"))["stage"] == "submitted"
    assert len(backend.get_snapshot(A)["new_tickets"]) == 1
    assert not backend.get_snapshot(B)["new_tickets"]
    await send(START, "clear")
    await send(f"{B} 退款记录", "clear")
    await send("取消", "clear")
    assert not (await send("再查一次", "clear")).get("inquiry_order")
    await send(f"{B} 退款记录", "failed")
    await send("ORD-20261204-004 还能退多少", "failed")
    assert not (await send("再查一次", "failed")).get("inquiry_order")
    print("PASS 50 turns, SQLite reopen, recap, fresh tools, isolation and final confirmation")
    return metrics


async def decisions():
    backend = SandboxBackend()
    graph = agent.build_aftersales_graph().compile(checkpointer=MemorySaver())

    async def send(text, thread):
        opts = dict(thread_id=thread, user_id="U-1001", mcp_client=backend)
        return await graph.ainvoke({"messages": [HumanMessage(content=text)]}, {"configurable": opts})

    with patch.object(agent, "_classify_reason", new=AsyncMock(return_value="DISLIKED")):
        await send(START, "correction")
        revised = await send("不是寄错了，确认", "correction")
        assert revised["needs_reason_choice"] and not revised.get("request_id")
        assert not revised.get("reason_code") and revised["stage"] == "collecting"
        for i, phrase in enumerate(("寄错了还有破损", "并没有破损", "我不喜欢但也有质量问题", "可能发错",
                                    "我自己选错了但外壳有划痕", "使用时失灵", "不知道为什么", "没有质量问题")):
            state = await send(f"{A} 杯刷退一件，{phrase}", str(i))
            assert state.get("needs_reason_choice") and not state.get("reason_code"), phrase
            assert not (await send("确认", str(i))).get("request_id")
        state = await send(f"{A} 杯刷退一件，我自己选错了", "edit")
        assert state["stage"] == "confirming" and state["reason_code"] == "DISLIKED"
        edit = await send("有质量问题，也有破损", "edit")
        assert edit["needs_reason_choice"] and not edit.get("request_id") and not edit["reason_code"]
        assert not (await send("确认", "edit")).get("request_id")
        review = await send("5", "edit")
        assert review["request_id"] != state["request_id"] and "需人工审核" in review["messages"][-1].content
    with patch.object(agent, "_llm_extract_slots", new=AsyncMock(return_value={"reason_code": "DAMAGED"})):
        await send(f"{A} 杯刷退一件", "multi")
        state = await send("外壳断成几块了", "multi")
        assert state["stage"] == "confirming" and "商品破损" in state["messages"][-1].content
    assert not any(r["tool"] == "create_aftersales_ticket" for r in backend.tool_trace)
    print("PASS uncertainty, conflicts, model disagreement, reason changes and multiple turns")


async def main(live):
    memory = {"recent": ["查询退款记录"] * 5 + ["核实原因"], "counts": {"暂停申请": 133}}
    current = "a" * context.MAX_TURN_BYTES
    prompt = "x" * (context.MAX_INPUT_UNITS - context.FRAMING_RESERVE - len(current) - 180)
    messages = context.model_messages(prompt, current, {"conversation_memory": memory})
    assert messages[1].content == current and context.input_units(messages) <= context.MAX_INPUT_UNITS
    assert "核实原因" in messages[0].content and messages[0].content.count("查询退款记录") < 5
    for prompt, text in (("", "好" * 342), ("x" * context.MAX_INPUT_UNITS, "确认")):
        try:
            context.model_messages(prompt, text)
        except ValueError:
            continue
        raise AssertionError("input limit")
    local = ROOT / ".local"
    local.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=local) as directory:
        metrics = await conversation(str(Path(directory) / "sessions.sqlite"), live)
    await decisions()
    if live:
        (ROOT / "docs/p0-context.json").write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--glm", action="store_true")
    args = parser.parse_args()
    if args.glm:
        import glm_benchmark
        assert glm_benchmark.settings.COMPATIBLE_MODEL == "glm-4-flash"
    from workflow_benchmark import agent, HumanMessage, MemorySaver, SandboxBackend
    from agents.aftersales_agent import context
    from langchain_core.callbacks import AsyncCallbackHandler
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
    asyncio.run(main(args.glm))
