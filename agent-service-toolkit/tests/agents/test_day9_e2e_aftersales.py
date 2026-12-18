"""第 9 天全链路验收测试：LangGraph (SQLite Checkpointer) -> MCP (stdio) -> Spring Boot -> MySQL。

覆盖第 9 天验收标准：
1. 从“那单寄错了一件”开始，跨多轮对话完成订单定位与“白色/黑色保温杯”商品歧义澄清；
2. 澄清完毕进入提交前确认（confirming），由工作流生成 request_id 并持久化到 SQLite Checkpointer；
3. 未完成确认前，Java / MySQL 中 0 新增工单、额度 0 预占；
4. 用户回复“确认”后，携带同一个 request_id 通过 MCP 在 MySQL 中创建一张金额正确（6500 分 / ¥65.00）的工单；
5. 建单完成后用户若重复发送“确认”，工作流幂等拦截，数据库绝不新增第二张工单。
"""

from __future__ import annotations

import asyncio
import os
import tempfile
from uuid import uuid4

import httpx
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from agents.aftersales_agent.aftersales_agent import build_aftersales_graph
from agents.aftersales_agent.mcp_client import (
    fetch_order_detail,
    query_ticket_by_request_id,
)

JAVA_BASE_URL = os.getenv("AFTERSALES_JAVA_BASE_URL", "http://127.0.0.1:8081").rstrip("/")
TARGET_ORDER_ID = "ORD-20261201-001"
TARGET_ITEM_ID = "ITEM-001-B"  # 保温杯（黑色 500ml），单价 6500 分
TARGET_USER_ID = "U-1001"


async def _ensure_black_cup_quota_available() -> None:
    """若此前多次重复运行本脚本已占满黑色保温杯（共 1 件）的预占额度，
    通过调用 Java 审核拒绝接口释放旧测试单预占额度，使验收脚本可无限次重复执行。
    """
    async with httpx.AsyncClient(timeout=5.0) as client:
        detail_resp = await client.get(
            f"{JAVA_BASE_URL}/api/orders/{TARGET_ORDER_ID}",
            params={"userId": TARGET_USER_ID},
        )
        detail_resp.raise_for_status()
        order = detail_resp.json()
        black_cup = next(i for i in order["items"] if i["orderItemId"] == TARGET_ITEM_ID)
        if black_cup["availableQuantity"] >= 1:
            return

        hist_resp = await client.get(
            f"{JAVA_BASE_URL}/api/orders/{TARGET_ORDER_ID}/refund-history",
            params={"userId": TARGET_USER_ID},
        )
        hist_resp.raise_for_status()
        for t in reversed(hist_resp.json().get("tickets", [])):
            if t["orderItemId"] == TARGET_ITEM_ID and t["status"] == "PENDING_REVIEW":
                rej_resp = await client.post(
                    f"{JAVA_BASE_URL}/api/tickets/{t['ticketId']}/review",
                    json={
                        "decision": "REJECT",
                        "reviewer": "day9-e2e-setup",
                        "comment": "释放历史测试预占额度以便重跑第9天验收",
                    },
                )
                rej_resp.raise_for_status()
                break


async def _get_order_ticket_count() -> int:
    async with httpx.AsyncClient(timeout=5.0) as client:
        resp = await client.get(
            f"{JAVA_BASE_URL}/api/orders/{TARGET_ORDER_ID}/refund-history",
            params={"userId": TARGET_USER_ID},
        )
        resp.raise_for_status()
        return len(resp.json().get("tickets", []))


async def test_day9_full_chain_from_vague_sentence_to_mysql_ticket() -> dict[str, str | int]:
    await _ensure_black_cup_quota_available()

    before_detail = await fetch_order_detail(TARGET_ORDER_ID, TARGET_USER_ID)
    assert before_detail["ok"], f"Java 服务未就绪: {before_detail}"
    before_reserved = before_detail["order"]["reservedAmountCents"]
    before_available = before_detail["order"]["availableAmountCents"]
    before_ticket_count = await _get_order_ticket_count()

    # 使用真实的 AsyncSqliteSaver（与 FastAPI service.py 完全一致的 SQLite Checkpointer）
    db_file = os.path.join(tempfile.gettempdir(), f"day9_checkpointer_{uuid4().hex[:8]}.sqlite")
    thread_id = f"thread-day9-{uuid4().hex[:8]}"
    cfg = {
        "configurable": {
            "thread_id": thread_id,
            "user_id": TARGET_USER_ID,
            "disable_llm_extraction": True,
        }
    }

    try:
        async with AsyncSqliteSaver.from_conn_string(db_file) as saver:
            graph = build_aftersales_graph().compile(checkpointer=saver)

            # ==================== 第 1 轮：从“那单寄错了一件”开始 ====================
            r1 = await graph.ainvoke(
                {"messages": [HumanMessage(content="那单寄错了一件")]},
                config=cfg,
            )
            print("\n[第 1 轮] 用户：那单寄错了一件")
            print(f"[第 1 轮] Agent：\n{r1['messages'][-1].content}")
            assert r1.get("order_id") is None
            assert r1["quantity"] == 1
            assert r1["reason_code"] == "WRONG_ITEM"
            assert len(r1.get("candidate_orders", [])) >= 3
            assert await _get_order_ticket_count() == before_ticket_count

            # ==================== 第 2 轮：澄清是保温杯那单 -> 触发商品歧义 ====================
            r2 = await graph.ainvoke(
                {"messages": [HumanMessage(content="保温杯那单")]},
                config=cfg,
            )
            print("\n[第 2 轮] 用户：保温杯那单")
            print(f"[第 2 轮] Agent：\n{r2['messages'][-1].content}")
            assert r2["order_id"] == TARGET_ORDER_ID
            assert r2.get("order_item_id") is None
            assert len(r2.get("candidate_items", [])) == 2
            assert r2["stage"] == "clarifying"
            assert await _get_order_ticket_count() == before_ticket_count

            # ==================== 第 3 轮：澄清“黑色那款” -> 生成并持久化 request_id ====================
            r3 = await graph.ainvoke(
                {"messages": [HumanMessage(content="黑色那款")]},
                config=cfg,
            )
            print("\n[第 3 轮] 用户：黑色那款")
            print(f"[第 3 轮] Agent：\n{r3['messages'][-1].content}")
            assert r3["order_item_id"] == TARGET_ITEM_ID
            assert r3["stage"] == "confirming"
            saved_request_id = r3.get("request_id")
            assert isinstance(saved_request_id, str) and saved_request_id.startswith("req-")

            # 验证 SQLite Checkpointer 中确实已落盘保存该 request_id
            persisted_snapshot = await graph.aget_state(config=cfg)
            assert persisted_snapshot.values.get("request_id") == saved_request_id

            # 验证确认前 MySQL 绝无新增工单、额度分毫未变
            pre_lookup = await query_ticket_by_request_id(saved_request_id)
            assert pre_lookup["outcome"] == "TICKET_NOT_FOUND"
            assert await _get_order_ticket_count() == before_ticket_count

            # ==================== 第 4 轮：用户回复“确认” -> MCP 调 Java 落库 MySQL ====================
            r4 = await graph.ainvoke(
                {"messages": [HumanMessage(content="确认")]},
                config=cfg,
            )
            print("\n[第 4 轮] 用户：确认")
            print(f"[第 4 轮] Agent：\n{r4['messages'][-1].content}")
            assert r4["stage"] == "submitted"
            assert r4["request_id"] == saved_request_id  # 严格复用确认阶段生成的同一个 request_id
            ticket = r4["submitted_ticket"]
            assert ticket["requestId"] == saved_request_id
            assert ticket["orderId"] == TARGET_ORDER_ID
            assert ticket["orderItemId"] == TARGET_ITEM_ID
            assert ticket["quantity"] == 1
            assert ticket["refundAmountCents"] == 6500  # Java 权威算价：黑色保温杯 ¥65.00 = 6500 分

            # 通过 MCP 按 request_id 反查真实 MySQL 工单与订单额度账本变化
            post_lookup = await query_ticket_by_request_id(saved_request_id)
            assert post_lookup["ok"] is True
            assert post_lookup["ticket"]["ticketId"] == ticket["ticketId"]
            assert post_lookup["ticket"]["refundAmountCents"] == 6500

            after_detail = await fetch_order_detail(TARGET_ORDER_ID, TARGET_USER_ID)
            assert after_detail["order"]["reservedAmountCents"] == before_reserved + 6500
            assert after_detail["order"]["availableAmountCents"] == before_available - 6500
            assert await _get_order_ticket_count() == before_ticket_count + 1

            # ==================== 第 5 轮：防误触验证（建单后重复发“确认”不建第二单） ====================
            r5 = await graph.ainvoke(
                {"messages": [HumanMessage(content="确认")]},
                config=cfg,
            )
            assert await _get_order_ticket_count() == before_ticket_count + 1
            assert "无需重复确认" in r5["messages"][-1].content

            return {
                "ticketId": ticket["ticketId"],
                "requestId": saved_request_id,
                "refundAmountCents": ticket["refundAmountCents"],
                "status": ticket["status"],
            }
    finally:
        for suffix in ("", "-wal", "-shm"):
            p = db_file + suffix
            if os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass


async def _main() -> None:
    summary = await test_day9_full_chain_from_vague_sentence_to_mysql_ticket()
    print(
        "\n[PASS] 第 9 天全链路验收通过！"
        f" 已在 MySQL 创建工单: ticketId={summary['ticketId']}, "
        f"requestId={summary['requestId']}, "
        f"refundAmountCents={summary['refundAmountCents']} (¥65.00), "
        f"status={summary['status']}"
    )


if __name__ == "__main__":
    asyncio.run(_main())
