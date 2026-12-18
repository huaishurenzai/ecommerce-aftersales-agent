"""第 13 天并发测试 B：不同 request_id 并发竞争同一订单/商品额度（防超退）。

针对 ORD-20261201-001 的 ITEM-001-A（共 2 件可退，单价 ¥60）：
- 并发发起 N 个不同 request_id 的退款申请，每个申请退 1 件；
- 预期恰好 2 个返回 201 Created，其余 N-2 个返回 409 INSUFFICIENT_REFUND_QUOTA；
- 直查真实 MySQL：恰好 2 张工单，预占数量 2，预占金额 12000（绝不超退）。

可单独重跑（每次运行前自动重置 MySQL 中的演示订单）：
    python scripts/day13_concurrency_quota_race.py --concurrency 10 --rounds 3
"""

from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import threading
import time
from typing import Any
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent))

from day13_common import fetch_order_db_snapshot, post_ticket, reset_demo_order  # noqa: E402


def run_one_round(java_url: str, concurrency: int, round_no: int) -> None:
    reset_demo_order("ORD-20261201-001")
    batch_id = f"r{round_no}-{uuid4().hex[:6]}"
    barrier = threading.Barrier(concurrency)

    def _worker(idx: int) -> tuple[int, dict[str, Any], float]:
        payload = {
            "requestId": f"req-d13-race-{batch_id}-{idx}",
            "userId": "U-1001",
            "orderId": "ORD-20261201-001",
            "orderItemId": "ITEM-001-A",
            "quantity": 1,
            "reasonCode": "WRONG_ITEM",
            "reasonDetail": f"并发额度竞争测试 worker-{idx}",
        }
        barrier.wait()
        return post_ticket(java_url, payload, trace_id=f"trc-d13-race-{batch_id}-w{idx}")

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        results = list(pool.map(_worker, range(concurrency)))
    wall_ms = (time.perf_counter() - t0) * 1000

    status_counts = Counter(code for code, _, _ in results)
    created = [body for code, body, _ in results if code == 201]
    rejected = [body for code, body, _ in results if code == 409]

    assert status_counts[201] == 2, f"Expected exactly 2 created, got {status_counts}: {results}"
    assert status_counts[409] == concurrency - 2, f"Expected {concurrency - 2} rejected, got {status_counts}"
    assert all(b.get("idempotentReplay") is False for b in created), created
    assert all(b.get("errorCode") == "INSUFFICIENT_REFUND_QUOTA" for b in rejected), rejected
    assert len({b.get("ticketId") for b in created}) == 2

    snap = fetch_order_db_snapshot("ORD-20261201-001", "ITEM-001-A")
    assert len(snap["tickets"]) == 2, snap["tickets"]
    assert snap["order"]["reserved_amount_cents"] == 12000, snap["order"]
    assert snap["item"]["reserved_quantity"] == 2, snap["item"]
    assert snap["item"]["reserved_amount_cents"] == 12000, snap["item"]

    print(
        f"[PASS] B 额度竞争 Round {round_no}: n={concurrency} wall={wall_ms:.0f}ms "
        f"created_201=2 rejected_409={concurrency - 2} "
        f"mysql_tickets=2 item_reserved_qty=2 order_reserved=12000"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Day 13 并发测试 B：不同 request_id 竞争同一订单额度")
    parser.add_argument("--java-url", default="http://127.0.0.1:8081")
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument("--rounds", type=int, default=3)
    args = parser.parse_args()

    for r in range(1, args.rounds + 1):
        run_one_round(args.java_url, args.concurrency, r)
    print(f"\n[ALL PASS] 并发测试 B（{args.rounds} 轮，并发 {args.concurrency}，可用额度 2 件）全部通过！")


if __name__ == "__main__":
    main()
