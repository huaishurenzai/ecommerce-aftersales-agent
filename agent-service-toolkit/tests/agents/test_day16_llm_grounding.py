"""验证跨轮实体保护和模型建议的退款原因确认。"""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
from unittest.mock import AsyncMock, patch

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "evals"))
sys.path.insert(0, str(REPO_ROOT / "agent-service-toolkit" / "src"))

from langchain_core.messages import HumanMessage  # noqa: E402
from langgraph.checkpoint.memory import MemorySaver  # noqa: E402

from agents.aftersales_agent.aftersales_agent import build_aftersales_graph  # noqa: E402
from sandbox_backend import SandboxBackend  # noqa: E402


async def test_ungrounded_llm_slots_do_not_overwrite_locked_state() -> None:
    agent_mod = sys.modules["agents.aftersales_agent.aftersales_agent"]
    backend = SandboxBackend()
    graph = build_aftersales_graph().compile(checkpointer=MemorySaver())
    cfg = {
        "configurable": {
            "thread_id": "d16-grounding-1",
            "user_id": "U-1001",
            "trace_id": "trc-d16-grounding",
            "disable_llm_extraction": False,
            "mcp_client": backend,
        }
    }

    r1 = await graph.ainvoke(
        {"messages": [HumanMessage(content="订单 ORD-20261201-001 的杯刷退 1 件")]},
        config=cfg,
    )
    assert r1["order_item_id"] == "ITEM-001-C"
    assert r1["product_name"] == "杯刷"
    assert r1["quantity"] == 1

    hallucinated_json = {
        "order_id": "ORD-20261209-999",
        "product_query": "杯子",
        "quantity": 99,
        "reason_code": "DAMAGED",
        "confirmed": None,
    }
    with patch.object(agent_mod, "_llm_extract_slots", new=AsyncMock(return_value=hallucinated_json)) as extract:
        r2 = await graph.ainvoke(
            {"messages": [HumanMessage(content="拆包时外壳已经断成两半")]},
            config=cfg,
        )

    extract.assert_awaited_once()
    assert r2["stage"] == "collecting" and r2["needs_reason_choice"]
    assert r2["order_id"] == "ORD-20261201-001"
    assert r2["order_item_id"] == "ITEM-001-C"
    assert r2["product_name"] == "杯刷"
    assert r2["quantity"] == 1
    assert r2["reason_candidate"] == "DAMAGED" and not r2.get("reason_code")
    blocked = await graph.ainvoke({"messages": [HumanMessage(content="确认")]}, config=cfg)
    assert blocked["stage"] == "collecting" and not blocked.get("request_id")
    review = await graph.ainvoke({"messages": [HumanMessage(content="4")]}, config=cfg)
    assert review["stage"] == "confirming" and review["reason_code"] == "DAMAGED"

    r3 = await graph.ainvoke({"messages": [HumanMessage(content="确认")]}, config=cfg)
    assert r3["stage"] == "submitted"
    assert r3["submitted_ticket"]["status"] == "PENDING_REVIEW"
    assert "R2_SENSITIVE_REASON" in (r3["submitted_ticket"]["reviewReason"] or "")
    print("[PASS] 第 16 天 LLM 原文对齐护栏单测通过：幻觉 product_query/order_id/quantity 均被拦截，reason_code 正常采纳。")


if __name__ == "__main__":
    asyncio.run(test_ungrounded_llm_slots_do_not_overwrite_locked_state())
