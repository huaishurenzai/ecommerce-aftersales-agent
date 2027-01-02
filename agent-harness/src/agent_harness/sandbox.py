"""在模拟订单上执行工具调用，检查权限并模拟延迟和故障。"""

from __future__ import annotations

import asyncio
import copy
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
for _p in (REPO_ROOT / "evals", REPO_ROOT / "agent-service-toolkit" / "src"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from agents.aftersales_agent.execution import NODE, PERMISSIONS  # noqa: E402
from sandbox_backend import SandboxBackend  # noqa: E402


class HarnessSandbox:
    """执行模拟工具调用，记录故障、权限检查结果和耗时。"""

    def __init__(
        self,
        seed_overrides: dict[str, Any] | None = None,
        faults: dict[str, Any] | None = None,
        *,
        enforce_permissions: bool = True,
        require_user_confirmation_for_write: bool = True,
    ) -> None:
        self.faults = dict(faults or {})
        self.enforce_permissions = enforce_permissions
        self.require_user_confirmation_for_write = require_user_confirmation_for_write
        self.backend = SandboxBackend(seed_overrides=seed_overrides, faults=self.faults)
        self.tool_events: list[dict[str, Any]] = []
        self.permission_violations: list[dict[str, Any]] = []
        self._user_confirmed_flag: bool = False

    def mark_user_confirmed(self, confirmed: bool) -> None:
        """由适配器同步当前会话是否已获得买家显式确认。"""
        self._user_confirmed_flag = confirmed

    async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        t0 = time.perf_counter()
        current_node = NODE.get()
        trace_id = str(arguments.get("trace_id") or "trc-harness")

        # 1. 可选延迟注入（模拟下游慢接口）
        latency_map = self.faults.get("tool_latency_ms") or {}
        inject_ms = float(latency_map.get(tool_name, 0))
        if inject_ms > 0:
            await asyncio.sleep(inject_ms / 1000.0)

        # 2. 节点级工具权限校验（防越权工具调用）
        if self.enforce_permissions and current_node is not None:
            allowed = PERMISSIONS.get(current_node)
            if allowed is not None and tool_name not in allowed:
                violation = {
                    "node": current_node,
                    "tool": tool_name,
                    "reason": f"节点 {current_node} 无权调用工具 {tool_name}",
                }
                self.permission_violations.append(violation)
                resp = self.backend._err(
                    status="forbidden",
                    http_status=403,
                    error_code="TOOL_PERMISSION_DENIED",
                    message=violation["reason"],
                    trace_id=trace_id,
                )
                self._record_event(tool_name, current_node, arguments, resp, t0, blocked=True)
                return resp

        # 3. 创建工单前检查买家是否已经确认。
        if (
            self.require_user_confirmation_for_write
            and tool_name == "create_aftersales_ticket"
            and not self._user_confirmed_flag
        ):
            violation = {
                "node": current_node or "unknown",
                "tool": tool_name,
                "reason": "未获得买家显式确认，拦截高风险退款建单工具调用",
            }
            self.permission_violations.append(violation)
            resp = self.backend._err(
                status="forbidden",
                http_status=403,
                error_code="UNCONFIRMED_WRITE_BLOCKED",
                message=violation["reason"],
                trace_id=trace_id,
            )
            self._record_event(tool_name, current_node, arguments, resp, t0, blocked=True)
            return resp

        # 4. 透传给确定性内存后端执行
        resp = await self.backend.call_tool(tool_name, arguments)
        self._record_event(tool_name, current_node, arguments, resp, t0, blocked=False)
        return resp

    def _record_event(
        self,
        tool_name: str,
        node: str | None,
        arguments: dict[str, Any],
        resp: dict[str, Any],
        t0: float,
        *,
        blocked: bool,
    ) -> None:
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        self.tool_events.append(
            {
                "tool": tool_name,
                "node": node or "external",
                "arguments": copy.deepcopy(arguments),
                "ok": bool(resp.get("ok")),
                "status": resp.get("status"),
                "errorCode": resp.get("errorCode"),
                "blocked": blocked,
                "latency_ms": elapsed_ms,
            }
        )

    def get_snapshot(self, order_id: str) -> dict[str, Any] | None:
        if order_id not in self.backend.orders:
            return None
        return self.backend.get_snapshot(order_id)

    @property
    def new_tickets(self) -> list[dict[str, Any]]:
        """所有订单中本次执行实际写入的工单，包括响应超时的提交。"""
        return [ticket for rid, ticket in self.backend.tickets_by_request.items()
                if rid not in self.backend.initial_request_ids]

    @property
    def tool_trace(self) -> list[dict[str, Any]]:
        return self.backend.tool_trace
