"""第 13 天并发测试 A：同一 request_id 并发重复提交（幂等重放 + 内容冲突）。

可单独重跑（每次运行前自动重置 MySQL 中的演示订单 ORD-20261201-001）：
    python scripts/day13_concurrency_same_request.py --concurrency 10 --rounds 3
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


def _run_same_payload(java_url: str, concurrency: int, round_no: int) -> None:
    reset_demo_order("ORD-20261201-001")
    req_id = f"req-d13-idem-{round_no}-{uuid4().hex[:8]}"
    trace_id = f"trc-d13-idem-{round_no}-{uuid4().hex[:6]}"
    payload = {
        "requestId": req_id,
        "userId": "U-1001",
        "orderId": "ORD-20261201-001",
        "orderItemId": "ITEM-001-A",
        "quantity": 1,
        "reasonCode": "WRONG_ITEM",
        "reasonDetail": "并发同键同内容幂等测试",
    }

    barrier = threading.Barrier(concurrency)

    def _worker(idx: int) -> tuple[int, dict[str, Any], float]:
        barrier.wait()
        return post_ticket(java_url, payload, trace_id=f"{trace_id}-w{idx}")

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        results = list(pool.map(_worker, range(concurrency)))
    wall_ms = (time.perf_counter() - t0) * 1000

    status_counts = Counter(code for code, _, _ in results)
    replays = Counter(bool(body.get("idempotentReplay")) for _, body, _ in results)
    ticket_ids = {body.get("ticketId") for _, body, _ in results}

    assert set(status_counts.keys()).issubset({200, 201}), f"Unexpected statuses: {status_counts}, {results}"
    assert status_counts[201] == 1 and status_counts[200] == concurrency - 1, status_counts
    assert replays[False] == 1 and replays[True] == concurrency - 1, replays
    assert len(ticket_ids) == 1, ticket_ids

    snap = fetch_order_db_snapshot("ORD-20261201-001", "ITEM-001-A")
    assert len(snap["tickets"]) == 1, snap["tickets"]
    assert snap["order"]["reserved_amount_cents"] == 6000, snap["order"]
    assert snap["item"]["reserved_quantity"] == 1, snap["item"]
    assert snap["item"]["reserved_amount_cents"] == 6000, snap["item"]

    print(
        f"[PASS] A1 同键同内容 Round {round_no}: n={concurrency} wall={wall_ms:.0f}ms "
        f"http={dict(status_counts)} ticketId={next(iter(ticket_ids))} "
        f"mysql_tickets=1 reserved=6000"
    )


def _run_conflicting_payload(java_url: str, concurrency: int, round_no: int) -> None:
    reset_demo_order("ORD-20261201-001")
    req_id = f"req-d13-conf-{round_no}-{uuid4().hex[:8]}"
    trace_id = f"trc-d13-conf-{round_no}-{uuid4().hex[:6]}"
    payload_a = {
        "requestId": req_id,
        "userId": "U-1001",
        "orderId": "ORD-20261201-001",
        "orderItemId": "ITEM-001-A",
        "quantity": 1,
        "reasonCode": "WRONG_ITEM",
        "reasonDetail": "变体A：退1件",
    }
    payload_b = {
        "requestId": req_id,
        "userId": "U-1001",
        "orderId": "ORD-20261201-001",
        "orderItemId": "ITEM-001-A",
        "quantity": 2,
        "reasonCode": "DISLIKED",
        "reasonDetail": "变体B：退2件",
    }

    barrier = threading.Barrier(concurrency)

    def _worker(idx: int) -> tuple[str, int, dict[str, Any]]:
        variant = "A" if idx % 2 == 0 else "B"
        payload = payload_a if variant == "A" else payload_b
        barrier.wait()
        code, body, _ = post_ticket(java_url, payload, trace_id=f"{trace_id}-w{idx}")
        return variant, code, body

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        results = list(pool.map(_worker, range(concurrency)))
    wall_ms = (time.perf_counter() - t0) * 1000

    successes = [(v, c, b) for v, c, b in results if c in (200, 201)]
    conflicts = [(v, c, b) for v, c, b in results if c == 409]
    assert len(successes) + len(conflicts) == concurrency, results
    assert all(b.get("errorCode") == "IDEMPOTENCY_CONFLICT" for _, _, b in conflicts), conflicts

    winning_variants = {v for v, _, _ in successes}
    assert len(winning_variants) == 1, winning_variants
    winner = next(iter(winning_variants))
    expected_win_count = sum(1 for i in range(concurrency) if ("A" if i % 2 == 0 else "B") == winner)
    assert len(successes) == expected_win_count, (len(successes), expected_win_count)
    assert len(conflicts) == concurrency - expected_win_count

    expected_qty = 1 if winner == "A" else 2
    expected_amount = expected_qty * 6000
    snap = fetch_order_db_snapshot("ORD-20261201-001", "ITEM-001-A")
    assert len(snap["tickets"]) == 1, snap["tickets"]
    assert snap["order"]["reserved_amount_cents"] == expected_amount, snap["order"]
    assert snap["item"]["reserved_quantity"] == expected_qty, snap["item"]

    print(
        f"[PASS] A2 同键异内容 Round {round_no}: n={concurrency} wall={wall_ms:.0f}ms "
        f"winner={winner} ok={len(successes)} conflict_409={len(conflicts)} "
        f"mysql_tickets=1 reserved={expected_amount}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Day 13 并发测试 A：同一 request_id 幂等与冲突")
    parser.add_argument("--java-url", default="http://127.0.0.1:8081")
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument("--rounds", type=int, default=3)
    args = parser.parse_args()

    for r in range(1, args.rounds + 1):
        _run_same_payload(args.java_url, args.concurrency, r)
        _run_conflicting_payload(args.java_url, args.concurrency, r)
    print(f"\n[ALL PASS] 并发测试 A（{args.rounds} 轮 × 2 场景，并发 {args.concurrency}）全部通过！")


if __name__ == "__main__":
    main()
