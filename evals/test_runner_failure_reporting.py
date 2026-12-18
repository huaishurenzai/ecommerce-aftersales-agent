"""验证回归运行器的两项核心契约：
1. 用例间数据隔离：同一订单连续跑两次全额/部分退款，彼此独立不串账；
2. 软断言失败报告：同一用例中同时写错金额、状态、预占额度时，报告全部精确指出哪几条检查失败。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "evals"))

from runner import render_markdown_report, run_case  # noqa: E402


async def main() -> None:
    # 1. 验证失败报告能一次性列出全部失败的检查项（soft assertions）
    failing_case = {
        "id": "SYNTH_fail_demo",
        "category": "synthetic",
        "title": "故意写错期望值以验证失败报告定位能力",
        "user_id": "U-1001",
        "target_order_id": "ORD-20261201-001",
        "turns": [
            "订单 ORD-20261201-001 的杯刷退 1 件，寄错了",
            "确认",
        ],
        "expected": {
            "final_stage": "submitted",
            "ticket_count": 1,
            "ticket": {
                "refund_amount_cents": 9999,   # 实际 1500
                "status": "PENDING_REVIEW",    # 实际 APPROVED
            },
            "order_quota": {
                "reserved_amount_cents": 9999, # 实际 1500
            },
        },
    }
    res = await run_case(failing_case)
    assert res.passed is False
    failed_names = {c.name for c in res.failed_checks}
    expected_failed = {
        "ticket.refund_amount_cents",
        "ticket.status",
        "order_quota.reserved_amount_cents",
    }
    assert failed_names == expected_failed, f"Expected {expected_failed}, got {failed_names}"

    md = render_markdown_report([res], case_files=["synthetic"], use_llm=False)
    for name in expected_failed:
        assert f"`{name}`" in md, f"Missing {name} in markdown report"
    assert "`9999`" in md and "`1500`" in md
    assert "`PENDING_REVIEW`" in md and "`APPROVED`" in md

    # 2. 验证隔离性：两条用例都退同一个只有 1 件的黑色保温杯（ITEM-001-B），两条都应各自成功
    case_iso = {
        "id": "SYNTH_iso_1",
        "target_order_id": "ORD-20261201-001",
        "turns": [
            "订单 ORD-20261201-001 的黑色保温杯退 1 件，寄错了",
            "确认",
        ],
        "expected": {
            "final_stage": "submitted",
            "ticket_count": 1,
            "order_quota": {"reserved_amount_cents": 6500},
        },
    }
    r1 = await run_case(case_iso)
    r2 = await run_case({**case_iso, "id": "SYNTH_iso_2"})
    assert r1.passed and r2.passed, (r1.failed_checks, r2.failed_checks)

    print("[PASS] 回归运行器自检通过：失败报告可精确指出全部 3 条失败检查项，且用例间初始数据完全隔离。")


if __name__ == "__main__":
    asyncio.run(main())
