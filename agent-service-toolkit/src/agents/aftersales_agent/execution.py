"""Per-request accounting for the authenticated refund graph."""
import asyncio
from contextvars import ContextVar
from time import monotonic

from langchain_core.runnables import RunnableConfig

NODE = ContextVar("refund_node", default=None)
PERMISSIONS = {
    "lookup_order_and_item": {"list_user_orders", "get_order_detail", "get_order_refund_history"},
    "handle_confirmation": {"get_partial_refund_rules"},
    "order_inquiry": {"get_order_detail", "get_order_refund_history", "get_refund_diagnosis"},
    "policy_inquiry": {"get_partial_refund_rules"},
    "submit_ticket": {"create_aftersales_ticket"},
    "recover_submit": {"get_ticket_by_request_id"},
}


class TurnBudget:
    def __init__(self, models=3, tools=8, seconds=20):
        self.limit = {"model": models, "tool": tools}
        self.count = {"model": 0, "tool": 0}
        self.deadline = monotonic() + seconds
        self.events = []

    async def call(self, kind, fn, *args, **kwargs):
        start = monotonic()
        event = dict(node=NODE.get(), kind=kind)
        self.events.append(event)
        try:
            remaining = self.deadline - start
            if remaining <= 0 or self.count[kind] >= self.limit[kind]:
                event["status"] = "deadline" if remaining <= 0 else "limit"
                raise asyncio.TimeoutError(kind)
            self.count[kind] += 1
            result = await asyncio.wait_for(fn(*args, **kwargs), timeout=remaining)
            event["status"] = "ok"
            return result
        except BaseException as exc:
            event.setdefault("status", type(exc).__name__)
            raise
        finally:
            event["ms"] = round((monotonic() - start) * 1000)


async def invoke_model(model, messages, *, config, **kwargs):
    budget = config.get("configurable", {}).get("turn_budget")
    if budget is None:
        return await model.ainvoke(messages, config=config, **kwargs)
    return await budget.call("model", model.ainvoke, messages, config=config, **kwargs)


def observe(name, fn):
    async def run(state, config: RunnableConfig):
        budget = config.get("configurable", {}).get("turn_budget")
        token = NODE.set(name)
        start = monotonic()
        status = "ok"
        try:
            if name == "remember_turn":
                return fn(state)
            return await fn(state, config)
        except BaseException as exc:
            status = type(exc).__name__
            raise
        finally:
            NODE.reset(token)
            if budget is not None:
                budget.events.append(dict(node=name, kind="node", status=status,
                                          ms=round((monotonic() - start) * 1000)))
    return run
