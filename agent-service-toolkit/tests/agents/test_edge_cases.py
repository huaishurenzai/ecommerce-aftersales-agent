"""验证商品歧义、剩余额度不足和人工审核场景。"""

from __future__ import annotations

import asyncio
import os
from uuid import uuid4

import httpx
from langchain_core.messages import HumanMessage
from refund_checkpoint import RedisSaver

from agents.aftersales_agent.aftersales_agent import build_aftersales_graph
from agents.aftersales_agent.mcp_client import (
    fetch_order_detail,
    query_ticket_by_request_id,
)

JAVA_BASE_URL = os.getenv("AFTERSALES_JAVA_BASE_URL", "http://127.0.0.1:8081").rstrip("/")
TARGET_USER_ID = "U-1001"


async def _get_order_ticket_count(order_id: str) -> int:
    async with httpx.AsyncClient(timeout=5.0) as client:
        resp = await client.get(
            f"{JAVA_BASE_URL}/api/orders/{order_id}/refund-history",
            params={"userId": TARGET_USER_ID},
        )
        resp.raise_for_status()
        return len(resp.json().get("tickets", []))


async def _ensure_item_quota_available(order_id: str, order_item_id: str) -> None:
    """若之前运行测试已占满目标商品预占额度，通过审核拒绝释放以便重复运行本验收脚本。"""
    async with httpx.AsyncClient(timeout=5.0) as client:
        detail_resp = await client.get(
            f"{JAVA_BASE_URL}/api/orders/{order_id}",
            params={"userId": TARGET_USER_ID},
        )
        detail_resp.raise_for_status()
        order = detail_resp.json()
        item = next(i for i in order["items"] if i["orderItemId"] == order_item_id)
        if item["availableQuantity"] >= 1:
            return

        hist_resp = await client.get(
            f"{JAVA_BASE_URL}/api/orders/{order_id}/refund-history",
            params={"userId": TARGET_USER_ID},
        )
        hist_resp.raise_for_status()
        for t in reversed(hist_resp.json().get("tickets", [])):
            if t["orderItemId"] == order_item_id and t["status"] == "PENDING_REVIEW":
                rej_resp = await client.post(
                    f"{JAVA_BASE_URL}/api/tickets/{t['ticketId']}/review",
                    json={
                        "decision": "REJECT",
                        "reviewer": "edge-e2e-setup",
                        "comment": "释放测试订单预占的额度",
                    },
                )
                rej_resp.raise_for_status()
                break


async def test_case1_unresolvable_item_and_cancel_no_db_write() -> None:
    """用例 1：商品无法确定（歧义强行确认 / 未知商品 / 确认前取消）均绝不落库。"""
    order_id = "ORD-20261201-001"
    await _ensure_item_quota_available(order_id, "ITEM-001-A")
    before_detail = await fetch_order_detail(order_id, TARGET_USER_ID)
    assert before_detail["ok"], f"Java 服务未就绪: {before_detail}"
    before_reserved = before_detail["order"]["reservedAmountCents"]
    before_count = await _get_order_ticket_count(order_id)

    cfg = {
        "configurable": {
            "thread_id": f"thread-edge-c1-{uuid4().hex[:8]}",
            "user_id": TARGET_USER_ID,
            "disable_llm_extraction": True,
        }
    }
    async with RedisSaver.from_conn_string(uuid4().hex) as saver:
        graph = build_aftersales_graph().compile(checkpointer=saver)

        # 1a. 多商品歧义（白色 vs 黑色保温杯）
        r1 = await graph.ainvoke(
            {"messages": [HumanMessage(content="订单 ORD-20261201-001 的保温杯寄错了一件")]},
            config=cfg,
        )
        assert r1["stage"] == "clarifying"
        assert r1.get("request_id") is None

        # 1b. 商品未确定时直接回复“确认” -> 必须拦截，0 写库
        r2 = await graph.ainvoke(
            {"messages": [HumanMessage(content="确认")]},
            config=cfg,
        )
        assert r2["stage"] == "clarifying"
        assert r2.get("request_id") is None
        assert "尚未确定具体要退款的商品" in r2["messages"][-1].content
        assert await _get_order_ticket_count(order_id) == before_count

        # 1c. 提及订单里根本不存在的商品“吹风机” -> 必须拦截，0 写库
        r3 = await graph.ainvoke(
            {"messages": [HumanMessage(content="那退订单 ORD-20261201-001 里的吹风机 1 件")]},
            config=cfg,
        )
        assert r3["stage"] == "clarifying"
        assert r3.get("request_id") is None
        assert "未找到" in r3["messages"][-1].content
        assert await _get_order_ticket_count(order_id) == before_count

        # 1d. 明确选“白色保温杯”进入确认阶段，但回复“取消” -> 0 写库
        r4 = await graph.ainvoke(
            {"messages": [HumanMessage(content="白色保温杯")]},
            config=cfg,
        )
        assert r4["stage"] == "confirming"
        req_id = r4["request_id"]
        assert req_id and req_id.startswith("req-")
        assert await _get_order_ticket_count(order_id) == before_count

        r5 = await graph.ainvoke(
            {"messages": [HumanMessage(content="取消")]},
            config=cfg,
        )
        assert r5["stage"] == "cancelled"
        assert await _get_order_ticket_count(order_id) == before_count
        lookup = await query_ticket_by_request_id(req_id)
        assert lookup["outcome"] == "TICKET_NOT_FOUND"

        after_detail = await fetch_order_detail(order_id, TARGET_USER_ID)
        assert after_detail["order"]["reservedAmountCents"] == before_reserved
        print("[PASS] 用例 1 通过：商品歧义/强行确认/未知商品/取消提交 -> 数据库 0 新增工单、额度 0 预占")


async def test_case2_zero_refundable_quota_explains_history_and_no_db_write() -> None:
    """用例 2：商品已无可退额度（运动袜剩 0 件），联动历史退款说明且绝不建单。"""
    order_id = "ORD-20261202-002"
    before_detail = await fetch_order_detail(order_id, TARGET_USER_ID)
    assert before_detail["ok"], f"Java 服务未就绪: {before_detail}"
    before_reserved = before_detail["order"]["reservedAmountCents"]
    before_count = await _get_order_ticket_count(order_id)

    cfg = {
        "configurable": {
            "thread_id": f"thread-edge-c2-{uuid4().hex[:8]}",
            "user_id": TARGET_USER_ID,
            "disable_llm_extraction": True,
        }
    }
    async with RedisSaver.from_conn_string(uuid4().hex) as saver:
        graph = build_aftersales_graph().compile(checkpointer=saver)

        r1 = await graph.ainvoke(
            {"messages": [HumanMessage(content="订单 ORD-20261202-002 的运动袜我要退 1 件，寄错了")]},
            config=cfg,
        )
        reply = r1["messages"][-1].content
        print(f"\n[用例 2 Agent 回复]\n{reply}")
        assert r1["stage"] == "ineligible"
        assert r1["ineligible_reason"] == "ITEM_NO_REFUNDABLE_QUOTA"
        assert r1.get("request_id") is None
        assert "已无可退额度" in reply
        assert "TKT-20261206-0002" in reply  # 联动历史退款记录
        assert "纯棉 T 恤" in reply  # 给出同订单仍可退商品
        assert await _get_order_ticket_count(order_id) == before_count

        after_detail = await fetch_order_detail(order_id, TARGET_USER_ID)
        assert after_detail["order"]["reservedAmountCents"] == before_reserved
        print("[PASS] 用例 2 通过：已无可退额度拦截 + 展示历史退款明细 + 数据库 0 新增工单")


async def test_case3_manual_review_ticket_shows_pending_review() -> dict[str, str | int]:
    """用例 3：高金额 + 破损原因触发人工审核，确认前 0 写入，提交后准确显示待人工审核。"""
    order_id = "ORD-20261203-003"
    item_id = "ITEM-003-A"  # 无线降噪耳机（星耀黑），单价 18000 分（> 10000 分触发 R1_HIGH_AMOUNT）
    await _ensure_item_quota_available(order_id, item_id)

    before_detail = await fetch_order_detail(order_id, TARGET_USER_ID)
    assert before_detail["ok"], f"Java 服务未就绪: {before_detail}"
    before_reserved = before_detail["order"]["reservedAmountCents"]
    before_available = before_detail["order"]["availableAmountCents"]
    before_count = await _get_order_ticket_count(order_id)

    cfg = {
        "configurable": {
            "thread_id": f"thread-edge-c3-{uuid4().hex[:8]}",
            "user_id": TARGET_USER_ID,
            "disable_llm_extraction": True,
        }
    }
    async with RedisSaver.from_conn_string(uuid4().hex) as saver:
        graph = build_aftersales_graph().compile(checkpointer=saver)

        # 第 1 轮：收集完成进入确认，动态拉取规则提前预警需人工审核，此时数据库 0 写入
        r1 = await graph.ainvoke(
            {"messages": [HumanMessage(content="订单 ORD-20261203-003 的无线降噪耳机退 1 件，商品破损了")]},
            config=cfg,
        )
        reply1 = r1["messages"][-1].content
        print(f"\n[用例 3 第 1 轮确认卡片]\n{reply1}")
        assert r1["stage"] == "confirming"
        assert "需人工审核" in reply1
        assert "R1_HIGH_AMOUNT" in reply1
        assert "R2_SENSITIVE_REASON" in reply1
        assert await _get_order_ticket_count(order_id) == before_count

        # 第 2 轮：用户确认提交 -> MySQL 建单，状态为 PENDING_REVIEW，界面准确显示待人工审核
        r2 = await graph.ainvoke(
            {"messages": [HumanMessage(content="确认")]},
            config=cfg,
        )
        reply2 = r2["messages"][-1].content
        print(f"\n[用例 3 第 2 轮提交结果]\n{reply2}")
        assert r2["stage"] == "submitted"
        ticket = r2["submitted_ticket"]
        assert ticket["status"] == "PENDING_REVIEW"
        assert ticket["reviewRequired"] is True
        assert ticket["refundAmountCents"] == 18000
        assert "待人工审核" in reply2
        assert "PENDING_REVIEW" in reply2
        assert "单笔申请金额超过自动审批上限" in reply2
        assert "需人工核验凭证" in reply2

        after_detail = await fetch_order_detail(order_id, TARGET_USER_ID)
        assert after_detail["order"]["reservedAmountCents"] == before_reserved + 18000
        assert after_detail["order"]["availableAmountCents"] == before_available - 18000
        assert await _get_order_ticket_count(order_id) == before_count + 1
        print(
            f"[PASS] 用例 3 通过：人工审核工单 {ticket['ticketId']} 已落库 MySQL，"
            "状态 PENDING_REVIEW，预占 18000 分，界面准确显示「待人工审核」"
        )
        return {
            "ticketId": ticket["ticketId"],
            "requestId": ticket["requestId"],
            "status": ticket["status"],
            "reviewReason": ticket.get("reviewReason", ""),
        }


async def _main() -> None:
    await test_case1_unresolvable_item_and_cancel_no_db_write()
    await test_case2_zero_refundable_quota_explains_history_and_no_db_write()
    summary = await test_case3_manual_review_ticket_shows_pending_review()
    print(
        "\n[ALL PASS] 三类边界场景测试通过。"
        f" 待人工审核工单：{summary['ticketId']} (status={summary['status']}, reason={summary['reviewReason']})"
    )


if __name__ == "__main__":
    asyncio.run(_main())
