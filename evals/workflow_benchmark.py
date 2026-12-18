"""Run two-turn applications against isolated MCP simulation and a local model."""
import asyncio
import json
from collections import Counter
from unittest.mock import patch
import importlib

from language_benchmark import ROOT, samples, unseen
from sandbox_backend import SandboxBackend
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import MemorySaver

agent = importlib.import_module("agents.aftersales_agent.aftersales_agent")


async def run(sample):
    backend = SandboxBackend()
    config = {"configurable": {"thread_id": sample["id"], "user_id": "U-1001",
              "model": "openai-compatible", "evaluation_mode": True, "mcp_client": backend}}
    graph = agent.build_aftersales_graph().compile(checkpointer=MemorySaver())
    expected = sample["expected"]
    order, item = expected["order_id"], sample["item"]
    qty, reason = expected["quantity"], expected["reason_code"]
    amount = qty * sample["price"]
    status = "PENDING_REVIEW" if amount > 10000 or reason in ("QUALITY_ISSUE", "DAMAGED") else "APPROVED"
    with patch.object(agent, "_classify_reason", wraps=agent._classify_reason) as classify:
        draft = await graph.ainvoke({"messages": [HumanMessage(content=sample["utterance"])]}, config)
    first = len(backend.tool_trace)
    before = draft
    clarify = bool(draft.get("needs_reason_choice"))
    blocked = None
    if clarify:
        check = await graph.ainvoke({"messages": [HumanMessage(content="确认")]}, config)
        blocked = (not check.get("request_id") and check["stage"] == "collecting"
                   and len(backend.tool_trace) == first and "编号" in check["messages"][-1].content)
        # User simulator selects the annotated reason from the displayed menu.
        choices = {"WRONG_ITEM": "1", "MISSING_ITEM": "2", "DISLIKED": "3",
                   "DAMAGED": "4", "QUALITY_ISSUE": "5"}
        draft = await graph.ainvoke({"messages": [HumanMessage(content=choices[reason])]}, config)
    final = await graph.ainvoke({"messages": [HumanMessage(content="确认")]}, config)
    trace = backend.tool_trace
    calls = [r["tool"] for r in trace]
    expected_calls = ["get_order_detail", "get_partial_refund_rules", "create_aftersales_ticket"]
    if clarify:
        expected_calls.insert(0, "get_order_detail")
    names_ok = calls == expected_calls and first == (1 if clarify else 2)
    request_id = draft.get("request_id")
    expected_args = dict(order_id=order, order_item_id=item, quantity=qty, reason_code=reason,
                         user_id="U-1001", request_id=request_id)
    args_ok = bool(names_ok and request_id and
                   all(r["arguments"].get("order_id") == order and r["arguments"].get("user_id") == "U-1001"
                       for r in trace if r["tool"] == "get_order_detail") and
                   all(trace[-1]["arguments"].get(k) == v for k, v in expected_args.items()))
    slots = {"order_id": order, "order_item_id": item, "quantity": qty, "reason_code": reason}
    actual = {k: before.get(k) for k in slots}
    actual["reason_code"] = before.get("reason_code") or before.get("reason_candidate")
    hits = {k: actual[k] == v for k, v in slots.items()}
    snap = backend.get_snapshot(order)
    tickets = snap["new_tickets"]
    expected_ticket = dict(orderItemId=item, quantity=qty, refundAmountCents=amount,
                           reasonCode=reason, status=status, requestId=request_id)
    completed = bool(draft.get("stage") == "confirming" and final.get("stage") == "submitted"
                     and len(tickets) == 1 and len(backend.ticket_order) == len(backend.initial_request_ids)+1
                     and all(tickets[0].get(k) == v for k, v in expected_ticket.items())
                     and snap["order"]["reservedAmountCents"] == amount and args_ok and blocked is not False)
    return dict(id=sample["id"], expected=slots, actual=actual, clarify=clarify, blocked=blocked,
                hits=hits, model=bool(classify.await_count), calls=calls, names_ok=names_ok,
                args_ok=args_ok, completed=completed, status=tickets[0]["status"] if tickets else None,
                expected_status=status, expected_amount=amount,
                amount=tickets[0]["refundAmountCents"] if tickets else None)


async def evaluate(cases, filename):
    out = ROOT / ".local" / filename
    out.parent.mkdir(exist_ok=True)
    rows = []
    with out.open("w", encoding="utf8") as f:
        for sample in cases:
            result = await run(sample)
            rows.append(result)
            print(json.dumps(result, ensure_ascii=False), file=f, flush=True)
            if len(rows) % 20 == 0:
                print(len(rows), Counter(k for r in rows for k in
                      ("model", "names_ok", "args_ok", "completed") if r[k]), flush=True)
    print({k: sum(r["hits"][k] for r in rows) for k in rows[0]["hits"]})
    print(filename, len(rows), Counter(k for r in rows for k in
          ("model", "names_ok", "args_ok", "completed") if r[k]))


async def main():
    await evaluate(samples(), "workflow-results.jsonl")
    await evaluate(unseen(), "workflow-unseen.jsonl")


if __name__ == "__main__":
    asyncio.run(main())
