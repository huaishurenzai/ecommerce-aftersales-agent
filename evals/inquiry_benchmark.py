"""Run the same labeled questions with rules alone and with the configured GLM classifier."""
import asyncio
import json
import sys
from pathlib import Path

if "--glm" in sys.argv:
    from glm_benchmark import OUT
else:
    OUT = Path(__file__).resolve().parents[1] / ".local"

from runner import SandboxBackend, HumanMessage, build_aftersales_graph
from langgraph.checkpoint.memory import MemorySaver

ORDER = "ORD-20261202-002"
CASES = json.loads(Path(__file__).with_name("cases").joinpath("inquiry.json").read_text(encoding="utf8"))


async def evaluate(model):
    graph = build_aftersales_graph().compile(checkpointer=MemorySaver())
    output = OUT / ("inquiry-glm.jsonl" if model else "inquiry-rules.jsonl")
    rows = []
    OUT.mkdir(exist_ok=True, parents=True)
    with output.open("w", encoding="utf8") as file:
        for case in CASES:
            backend = SandboxBackend()
            cfg = dict(thread_id=case["id"], user_id="U-1001", mcp_client=backend,
                       model="openai-compatible", disable_llm_extraction=not model)
            state = await graph.ainvoke({"messages": [HumanMessage(content=ORDER + "，" + case["text"])]},
                                        {"configurable": cfg})
            plan = state.get("last_inquiry") or {}
            reply = state["messages"][-1].content
            gold = case["intents"]
            expected = []
            markers = []
            if "balance" in gold:
                expected.append("get_order_detail")
                markers.extend(["已退 ¥110.00", "剩余可退 ¥80.00"])
            if "balance" in gold or "history" in gold:
                expected.append("get_order_refund_history")
            if "history" in gold:
                markers.extend(["TKT-SEED-0001", "TKT-SEED-0002"])
            if "policy" in gold:
                expected.append("get_partial_refund_rules")
                markers.extend(["15 天", "¥100.00"])
            tools = [r["tool"] for r in backend.tool_trace]
            args = all(r["arguments"].get("order_id") == ORDER and r["arguments"].get("user_id") == "U-1001"
                       for r in backend.tool_trace if r["tool"] != "get_partial_refund_rules")
            row = dict(id=case["id"], expected=gold, predicted=plan.get("intents", []),
                       source=plan.get("source"), tools=tools, exact=plan.get("intents")==gold,
                       tools_ok=tools==expected and args, facts_ok=all(m in reply for m in markers),
                       writes=tools.count("create_aftersales_ticket"))
            rows.append(row)
            print(json.dumps(row), file=file, flush=True)
            if len(rows) % 5 == 0:
                print(len(rows), flush=True)
    print(output.name, {k: sum(r[k] for r in rows) for k in ("exact", "tools_ok", "facts_ok", "writes")})
    assert not any(r["writes"] for r in rows)


if __name__ == "__main__":
    asyncio.run(evaluate(False))
    if "--glm" in sys.argv:
        asyncio.run(evaluate(True))
