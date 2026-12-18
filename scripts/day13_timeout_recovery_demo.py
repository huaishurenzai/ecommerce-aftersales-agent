"""第 13 天：真实三端超时恢复演示脚本（LangGraph Agent -> MCP Server -> Java -> MySQL）。

前置条件：
1. MySQL 8 已在 127.0.0.1:3307 启动。
2. Java 服务已以延迟演示配置启动，例如：
   $env:SPRING_PROFILES_ACTIVE = 'local,demo'
   $env:AFTERSALES_DEMO_POST_COMMIT_DELAY_MS = '2500'
   .\\mvnw.cmd spring-boot:run

运行示例（在仓库根目录）：
   .\\agent-service-toolkit\\.venv\\Scripts\\python.exe scripts/day13_timeout_recovery_demo.py --java-log .local/java-day13-demo.out.log
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path
import re
import sys
import tempfile
import time
from uuid import uuid4

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))
sys.path.insert(0, str(REPO_ROOT / "agent-service-toolkit" / "src"))

from langchain_core.messages import HumanMessage  # noqa: E402
from langgraph.checkpoint.memory import MemorySaver  # noqa: E402

from agents.aftersales_agent.aftersales_agent import build_aftersales_graph  # noqa: E402
from day13_common import fetch_order_db_snapshot, reset_demo_order  # noqa: E402
from mcp_server.mcp_client import AftersalesMcpClient  # noqa: E402

_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3})\s+")


async def run_one_round(
    *,
    round_no: int,
    java_url: str,
    mcp_timeout: float,
    java_log_path: Path | None,
    post_wait_seconds: float,
) -> list[str]:
    reset_demo_order("ORD-20261201-001")
    trace_id = f"trc-d13-{uuid4().hex[:10]}"
    thread_id = f"thr-d13-{uuid4().hex[:8]}"
    agent_logs: list[str] = []

    class _ListHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            agent_logs.append(self.format(record))

    agent_logger = logging.getLogger("agents.aftersales_agent.aftersales_agent")
    handler = _ListHandler()
    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s.%(msecs)03d %(levelname)-5s [agent] %(name)s - %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    prev_level = agent_logger.level
    agent_logger.setLevel(logging.INFO)
    agent_logger.addHandler(handler)

    with tempfile.TemporaryDirectory() as td:
        mcp_log_path = Path(td) / "mcp-server.log"
        mcp_log_file = mcp_log_path.open("w", encoding="utf-8")
        mcp_client = AftersalesMcpClient(
            java_base_url=java_url,
            timeout_seconds=mcp_timeout,
            errlog=mcp_log_file,
        )
        try:
            graph = build_aftersales_graph().compile(checkpointer=MemorySaver())
            cfg = {
                "configurable": {
                    "thread_id": thread_id,
                    "user_id": "U-1001",
                    "trace_id": trace_id,
                    "disable_llm_extraction": True,
                    "mcp_client": mcp_client,
                    "max_submit_retries": 1,
                }
            }

            t_start = time.perf_counter()
            r1 = await graph.ainvoke(
                {"messages": [HumanMessage(content="订单 ORD-20261201-001 的杯刷退 1 件，寄错了")]},
                config=cfg,
            )
            assert r1["stage"] == "confirming", f"Round {round_no} expected confirming, got {r1.get('stage')}"
            req_id = r1["request_id"]

            r2 = await graph.ainvoke({"messages": [HumanMessage(content="确认")]}, config=cfg)
            elapsed_ms = (time.perf_counter() - t_start) * 1000

            assert r2["stage"] == "submitted", f"Round {round_no} expected submitted, got {r2.get('stage')}"
            assert r2["recovery_action"] == "RECOVERED_BY_LOOKUP", (
                f"Round {round_no} expected RECOVERED_BY_LOOKUP, got {r2.get('recovery_action')}"
            )
            assert r2["request_id"] == req_id
            assert r2["trace_id"] == trace_id
            ticket_id = r2["submitted_ticket"]["ticketId"]
        finally:
            mcp_client.close()
            mcp_log_file.close()
            agent_logger.removeHandler(handler)
            agent_logger.setLevel(prev_level)

        mcp_logs = [
            line.strip()
            for line in mcp_log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            if line.strip()
        ]

    # 等待 Java 完成延迟响应，确保 Finished post-commit response delay 日志落盘
    if post_wait_seconds > 0:
        await asyncio.sleep(post_wait_seconds)

    # 直查真实 MySQL 校验：只有 1 张工单、1 次额度预占
    snap = fetch_order_db_snapshot("ORD-20261201-001", "ITEM-001-C")
    assert len(snap["tickets"]) == 1, f"Expected 1 ticket in MySQL, got {snap['tickets']}"
    db_ticket = snap["tickets"][0]
    assert db_ticket["ticket_id"] == ticket_id
    assert db_ticket["request_id"] == req_id
    assert db_ticket["trace_id"] == trace_id
    assert db_ticket["refund_amount_cents"] == 1500
    assert snap["order"]["reserved_amount_cents"] == 1500, snap["order"]
    assert snap["item"]["reserved_quantity"] == 1, snap["item"]
    assert snap["item"]["reserved_amount_cents"] == 1500, snap["item"]

    print(
        f"[PASS] Round {round_no}: traceId={trace_id} requestId={req_id} ticketId={ticket_id} "
        f"recovery=RECOVERED_BY_LOOKUP elapsed={elapsed_ms:.0f}ms "
        f"mysql_tickets=1 order_reserved=1500 item_reserved_qty=1"
    )

    java_logs: list[str] = []
    if java_log_path and java_log_path.exists():
        java_logs = [
            line.strip()
            for line in java_log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            if f"[traceId={trace_id}]" in line
        ]

    merged = [
        line for line in (java_logs + mcp_logs + agent_logs) if f"[traceId={trace_id}]" in line
    ]
    merged.sort(key=lambda s: _TS_RE.match(s).group(1) if _TS_RE.match(s) else "")

    if java_logs:
        def _idx(substr: str) -> int:
            for i, line in enumerate(merged):
                if substr in line:
                    return i
            raise AssertionError(f"Missing log {substr!r} in:\n" + "\n".join(merged))

        i_commit = _idx("Transaction COMMITTED create_ticket")
        i_timeout = _idx("MCP timeout waiting for Java POST /api/tickets")
        i_recover = _idx("recover_submit: querying ticket by original requestId=")
        i_lookup = _idx("MCP -> Java GET /api/tickets/by-request/")
        i_hit = _idx("Lookup ticket hit")
        assert i_commit < i_timeout < i_recover < i_lookup < i_hit, (
            "Unexpected log order:\n" + "\n".join(merged)
        )
        print(f"       三端合并日志顺序验证通过（共 {len(merged)} 条）：commit < timeout < recover < lookup < hit")

    return merged


async def main() -> None:
    parser = argparse.ArgumentParser(description="Day 13 真实三端超时恢复演示")
    parser.add_argument("--java-url", default="http://127.0.0.1:8081")
    parser.add_argument("--mcp-timeout", type=float, default=0.6)
    parser.add_argument("--java-log", type=Path, default=None)
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--post-wait", type=float, default=2.2)
    parser.add_argument("--dump-log", type=Path, default=None, help="将最后一轮合并日志写入指定文件")
    args = parser.parse_args()

    last_merged: list[str] = []
    for r in range(1, args.rounds + 1):
        last_merged = await run_one_round(
            round_no=r,
            java_url=args.java_url,
            mcp_timeout=args.mcp_timeout,
            java_log_path=args.java_log,
            post_wait_seconds=args.post_wait,
        )

    if args.dump_log and last_merged:
        args.dump_log.write_text("\n".join(last_merged) + "\n", encoding="utf-8")
        print(f"合并日志已保存到: {args.dump_log}")


if __name__ == "__main__":
    asyncio.run(main())
