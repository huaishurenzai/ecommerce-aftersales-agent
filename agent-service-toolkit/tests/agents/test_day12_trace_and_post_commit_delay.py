"""第 12 天验收测试：事务提交后延迟响应 + Agent / MCP Server / Java 统一 trace_id 日志顺序。

验收目标：
- Agent、MCP Server、后端（Java）三条链路均记录同一个 trace_id；
- 后端在事务提交后延迟响应，调用方（MCP Server -> Agent）随后超时；
- Agent 携带同一个 trace_id 发起按原 request_id 的反查并命中已提交工单，不重复建单。

本测试拉起真实的 aftersales_mcp_server.py 子进程与真实的 LangGraph aftersales_agent，
默认对接内置的线程化本地 stub HTTP 服务（模拟“先提交落库、再延迟 1.8s 返回”的 Java 行为），
确保在无外部 MySQL/Java 进程时也能稳定复现并严格断言日志时间顺序。
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from pathlib import Path
import re
import threading
import time
from typing import Any
from urllib.parse import urlparse

from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import MemorySaver

from agents.aftersales_agent.aftersales_agent import build_aftersales_graph
from mcp_server.mcp_client import AftersalesMcpClient

_LOG_TS_PATTERN = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3})\s+")


def _now_ts() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def _start_delayed_java_stub(delay_seconds: float, log_lines: list[str]) -> tuple[ThreadingHTTPServer, dict[str, Any]]:
    tickets_by_request: dict[str, dict[str, Any]] = {}
    state = {"create_calls": 0, "lookup_calls": 0, "tickets_by_request": tickets_by_request}
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _write_json(self, code: int, payload: Any, trace_id: str) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            try:
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("X-Trace-Id", trace_id)
                self.end_headers()
                self.wfile.write(raw)
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                # 客户端已超时断开，属预期现象
                pass

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            trace_id = self.headers.get("X-Trace-Id", "trc-missing")

            if parsed.path == "/api/orders/ORD-20261201-001":
                self._write_json(
                    200,
                    {
                        "orderId": "ORD-20261201-001",
                        "userId": "U-1001",
                        "status": "DELIVERED",
                        "deliveredAt": "2026-12-06T14:00:00+08:00",
                        "availableAmountCents": 21500,
                        "items": [
                            {
                                "orderItemId": "ITEM-001-C",
                                "productName": "杯刷",
                                "unitPriceCents": 1500,
                                "availableQuantity": 1,
                            }
                        ],
                    },
                    trace_id,
                )
                return

            if parsed.path == "/api/rules/partial-refund":
                self._write_json(
                    200,
                    {
                        "aftersalesWindowDays": 15,
                        "autoApproveMaxAmountCents": 10000,
                        "autoApproveMaxDaysSinceDelivered": 7,
                        "manualReviewReasonCodes": ["DAMAGED", "QUALITY_ISSUE"],
                    },
                    trace_id,
                )
                return

            if parsed.path.startswith("/api/tickets/by-request/"):
                req_id = parsed.path.rsplit("/", 1)[-1]
                with lock:
                    state["lookup_calls"] += 1
                    log_lines.append(f"{_now_ts()} INFO  [java] [traceId={trace_id}] Lookup ticket by requestId={req_id}")
                    ticket = tickets_by_request.get(req_id)
                if ticket is None:
                    self._write_json(
                        404,
                        {"errorCode": "TICKET_NOT_FOUND", "message": "not found"},
                        trace_id,
                    )
                    return
                with lock:
                    log_lines.append(
                        f"{_now_ts()} INFO  [java] [traceId={trace_id}] Lookup ticket hit ticketId={ticket['ticketId']} requestId={req_id}"
                    )
                self._write_json(200, ticket, trace_id)
                return

            self._write_json(404, {"errorCode": "NOT_FOUND", "message": parsed.path}, trace_id)

        def do_POST(self) -> None:  # noqa: N802
            trace_id = self.headers.get("X-Trace-Id", "trc-missing")
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            req_id = body["requestId"]

            ticket = {
                "ticketId": f"TKT-D12-{req_id[-6:].upper()}",
                "requestId": req_id,
                "orderId": body["orderId"],
                "orderItemId": body["orderItemId"],
                "quantity": body["quantity"],
                "refundAmountCents": 1500,
                "reasonCode": body["reasonCode"],
                "status": "APPROVED",
                "reviewRequired": False,
                "reviewReason": None,
                "idempotentReplay": False,
                "traceId": trace_id,
            }
            with lock:
                state["create_calls"] += 1
                tickets_by_request[req_id] = ticket
                log_lines.append(
                    f"{_now_ts()} INFO  [java] [traceId={trace_id}] Transaction COMMITTED create_ticket ticketId={ticket['ticketId']} requestId={req_id}"
                )
                log_lines.append(
                    f"{_now_ts()} WARN  [java] [traceId={trace_id}] Injecting post-commit response delay {int(delay_seconds * 1000)}ms requestId={req_id}"
                )

            time.sleep(delay_seconds)
            self._write_json(201, ticket, trace_id)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, state


async def _run_day12_trace_and_delay_check(tmp_path: Path) -> None:
    trace_id = "trc-day12-e2e-001"
    java_logs: list[str] = []
    agent_logs: list[str] = []
    mcp_log_path = tmp_path / "mcp-server.log"

    class ListHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            agent_logs.append(self.format(record))

    agent_logger = logging.getLogger("agents.aftersales_agent.aftersales_agent")
    handler = ListHandler()
    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s.%(msecs)03d %(levelname)-5s [agent] %(name)s - %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    prev_level = agent_logger.level
    agent_logger.setLevel(logging.INFO)
    agent_logger.addHandler(handler)

    server, state = _start_delayed_java_stub(delay_seconds=1.5, log_lines=java_logs)
    port = server.server_address[1]
    mcp_log_file = mcp_log_path.open("w", encoding="utf-8")
    mcp_client = AftersalesMcpClient(
        java_base_url=f"http://127.0.0.1:{port}",
        timeout_seconds=0.4,
        errlog=mcp_log_file,
    )

    try:
        graph = build_aftersales_graph().compile(checkpointer=MemorySaver())
        cfg = {
            "configurable": {
                "thread_id": "d12-trace-case-1",
                "user_id": "U-1001",
                "trace_id": trace_id,
                "disable_llm_extraction": True,
                "mcp_client": mcp_client,
                "max_submit_retries": 1,
            }
        }

        r1 = await graph.ainvoke(
            {"messages": [HumanMessage(content="订单 ORD-20261201-001 的杯刷退 1 件，寄错了")]},
            config=cfg,
        )
        assert r1["stage"] == "confirming"
        assert r1["trace_id"] == trace_id
        req_id = r1["request_id"]

        r2 = await graph.ainvoke({"messages": [HumanMessage(content="确认")]}, config=cfg)
        assert r2["stage"] == "submitted"
        assert r2["recovery_action"] == "RECOVERED_BY_LOOKUP"
        assert r2["request_id"] == req_id
        assert r2["trace_id"] == trace_id
        assert state["create_calls"] == 1
        assert state["lookup_calls"] == 1
    finally:
        mcp_client.close()
        mcp_log_file.close()
        server.shutdown()
        server.server_close()
        agent_logger.removeHandler(handler)
        agent_logger.setLevel(prev_level)

    mcp_logs = [
        line.strip()
        for line in mcp_log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        if line.strip()
    ]
    all_traced = [
        line for line in (java_logs + mcp_logs + agent_logs) if f"[traceId={trace_id}]" in line
    ]
    all_traced.sort(key=lambda s: _LOG_TS_PATTERN.match(s).group(1) if _LOG_TS_PATTERN.match(s) else "")

    assert any("[java]" in line for line in all_traced), all_traced
    assert any("[mcp-server]" in line for line in all_traced), all_traced
    assert any("[agent]" in line for line in all_traced), all_traced

    def _find_idx(substr: str) -> int:
        for i, line in enumerate(all_traced):
            if substr in line:
                return i
        raise AssertionError(f"Missing log containing {substr!r}. Logs:\n" + "\n".join(all_traced))

    idx_commit = _find_idx("Transaction COMMITTED create_ticket")
    idx_mcp_timeout = _find_idx("MCP timeout waiting for Java POST /api/tickets")
    idx_agent_recover = _find_idx("recover_submit: querying ticket by original requestId=")
    idx_mcp_lookup = _find_idx("MCP -> Java GET /api/tickets/by-request/")
    idx_java_hit = _find_idx("Lookup ticket hit")

    assert idx_commit < idx_mcp_timeout < idx_agent_recover < idx_mcp_lookup < idx_java_hit, (
        "Unexpected log order:\n" + "\n".join(all_traced)
    )


def test_day12_trace_id_and_post_commit_delay_log_order(tmp_path: Path) -> None:
    asyncio.run(_run_day12_trace_and_delay_check(tmp_path))


if __name__ == "__main__":
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        asyncio.run(_run_day12_trace_and_delay_check(Path(td)))
    print("[PASS] Day 12 trace_id 与提交后延迟日志顺序验收通过")
