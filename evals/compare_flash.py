"""Compare direct GLM classification with production routing on simulated tools."""
import asyncio
import csv
import math
import time
from contextlib import ExitStack
from unittest.mock import patch

from glm_benchmark import OUT, ROOT, settings
from inquiry_benchmark import CASES, ORDER
from p0_benchmark import cases
from workflow_benchmark import agent, SandboxBackend, HumanMessage, MemorySaver
from agents.aftersales_agent import inquiry
from langchain_core.callbacks import AsyncCallbackHandler


class Usage(AsyncCallbackHandler):
    def __init__(self):
        self.calls = []

    async def on_llm_end(self, response, **kwargs):
        self.calls.append(response.generations[0][0].message.usage_metadata)


async def direct_plan(text, state, config):
    choices = await inquiry.classify(text, config)
    return dict(intents=[i for i in inquiry.SIGNALS if i in choices], source="model",
                order=inquiry.ORDER_ID.search(text).group())


async def measure(sample, kind, mode):
    backend = SandboxBackend()
    usage = Usage()
    opts = dict(thread_id=sample["id"], user_id="U-1001", model="openai-compatible",
                evaluation_mode=True, mcp_client=backend)
    config = dict(configurable=opts, callbacks=[usage])
    graph = agent.build_aftersales_graph().compile(checkpointer=MemorySaver())

    async def send(text):
        return await graph.ainvoke({"messages": [HumanMessage(content=text)]}, config)

    with ExitStack() as stack:
        if mode == "direct":
            if kind == "query":
                stack.enter_context(patch.object(agent, "make_plan", direct_plan))
            else:
                stack.enter_context(patch.object(agent, "reason_signals", return_value=(None, set(), False)))
                stack.enter_context(patch.object(agent, "accept_candidate", side_effect=lambda c, s: bool(c)))
        start = time.perf_counter()
        if kind == "query":
            state = await send(ORDER + "，" + sample["text"])
            gold = sample["intents"]
            got = state["last_inquiry"]["intents"]
            expected, predicted = "+".join(gold), "+".join(got)
            asked = False
            tools = []
            if "balance" in gold:
                tools.append("get_order_detail")
            if "history" in gold or "balance" in gold:
                tools.append("get_order_refund_history")
            if "policy" in gold:
                tools.append("get_partial_refund_rules")
            correct = tools == [r["tool"] for r in backend.tool_trace] and all(
                r["arguments"].get("order_id") == ORDER and r["arguments"].get("user_id") == "U-1001"
                for r in backend.tool_trace if r["tool"] != "get_partial_refund_rules")
            assert "create_aftersales_ticket" not in [r["tool"] for r in backend.tool_trace]
        else:
            state = await send(sample["utterance"])
            expected = sample["expected"]["reason_code"]
            predicted = state.get("reason_code") or state.get("reason_candidate") or ""
            asked = bool(state.get("needs_reason_choice"))
            if asked:
                state = await send(str(list(agent.REASON_LABELS).index(expected) + 1))
            assert state["stage"] == "confirming"
            result = await send("确认")
            ticket = result["submitted_ticket"]
            correct = (ticket["reasonCode"] == expected and ticket["orderItemId"] == sample["item"]
                       and ticket["quantity"] == 1 and ticket["refundAmountCents"] == sample["price"])
        ms = round((time.perf_counter() - start) * 1000)
    if mode == "direct":
        assert len(usage.calls) == 1
    assert all(usage.calls)
    return dict(kind=kind, id=sample["id"], mode=mode, expected=expected, predicted=predicted,
                exact=int(expected == predicted), asked=int(asked), correct=int(correct), ms=ms,
                calls=len(usage.calls), tokens=sum(call["total_tokens"] for call in usage.calls))


async def main():
    assert settings.COMPATIBLE_MODEL == "glm-4-flash"
    path = OUT / "paired-flash.csv"
    rows = []
    with path.open("w", encoding="utf8", newline="") as f:
        for kind, data in (("query", CASES), ("refund", list(cases()))):
            for i, sample in enumerate(data):
                for mode in (("direct", "hybrid") if i % 2 == 0 else ("hybrid", "direct")):
                    row = await measure(sample, kind, mode)
                    if not rows:
                        writer = csv.DictWriter(f, fieldnames=row.keys(), lineterminator="\n")
                        writer.writeheader()
                    rows.append(row)
                    writer.writerow(row)
                    f.flush()
                if i % 5 == 0:
                    print(kind, i+1, flush=True)
            for mode in ("direct", "hybrid"):
                group = [r for r in rows if r["kind"] == kind and r["mode"] == mode]
                print(kind, mode, {k: sum(r[k] for r in group) for k in ("exact","asked","correct","calls")},
                      "p95 ms", sorted(r["ms"] for r in group)[math.ceil(.95*len(group))-1],
                      "mean tokens", round(sum(r["tokens"] for r in group)/len(group), 1), flush=True)
    (ROOT / "docs/paired-flash.csv").write_bytes(path.read_bytes())


if __name__ == "__main__":
    asyncio.run(main())
