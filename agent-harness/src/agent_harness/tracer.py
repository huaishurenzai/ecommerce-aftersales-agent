"""记录节点执行、状态变化、工具调用及权限检查结果。"""

from __future__ import annotations

import copy
from typing import Any

from agent_harness.models import SpanEvent, TRACKED_STATE_KEYS, TraceRecord


def extract_tracked_state(state: dict[str, Any]) -> dict[str, Any]:
    """保存需要比较的状态字段。"""
    snap: dict[str, Any] = {}
    for k in TRACKED_STATE_KEYS:
        if k in state and state[k] is not None:
            val = state[k]
            snap[k] = copy.deepcopy(val) if isinstance(val, (dict, list)) else val
    return snap


def compute_state_diff(prev: dict[str, Any], update: dict[str, Any]) -> dict[str, Any]:
    """计算节点执行前后发生变化的字段。"""
    diff: dict[str, Any] = {}
    for k in TRACKED_STATE_KEYS:
        if k not in update:
            continue
        new_val = update[k]
        old_val = prev.get(k)
        if old_val != new_val:
            diff[k] = {"before": old_val, "after": new_val}
    return diff


class TrajectoryCollector:
    """汇总单条用例的节点、工具调用和最终状态。"""

    def __init__(self, case_id: str, profile: str, trace_id: str, turns: list[str]) -> None:
        self.trace = TraceRecord(
            case_id=case_id,
            profile=profile,
            trace_id=trace_id,
            turns=list(turns),
        )
        self._state_snapshot: dict[str, Any] = {}

    def record_node_span(
        self,
        turn_index: int,
        node_name: str,
        node_update: dict[str, Any],
        latency_ms: float,
        status: str = "ok",
    ) -> None:
        diff = compute_state_diff(self._state_snapshot, node_update)
        for k in TRACKED_STATE_KEYS:
            if k in node_update:
                self._state_snapshot[k] = copy.deepcopy(node_update[k])

        out_summary: dict[str, Any] = {}
        msgs = node_update.get("messages")
        if msgs:
            last_msg = msgs[-1]
            content = str(getattr(last_msg, "content", last_msg))
            out_summary["reply_preview"] = content[:120]

        self.trace.spans.append(
            SpanEvent(
                turn_index=turn_index,
                kind="node",
                name=node_name,
                status=status,
                latency_ms=round(latency_ms, 2),
                state_diff=diff,
                output_summary=out_summary,
            )
        )

    def record_tool_span(self, turn_index: int, event: dict[str, Any]) -> None:
        status = "blocked" if event.get("blocked") else ("ok" if event.get("ok") else str(event.get("status", "error")))
        self.trace.spans.append(
            SpanEvent(
                turn_index=turn_index,
                kind="tool",
                name=str(event["tool"]),
                status=status,
                latency_ms=float(event.get("latency_ms", 0.0)),
                input_summary={"node": event.get("node"), "args": event.get("arguments", {})},
                output_summary={"ok": event.get("ok"), "errorCode": event.get("errorCode")},
            )
        )

    def record_guard_event(
        self,
        turn_index: int,
        guard_name: str,
        reason: str,
        user_input: str,
        latency_ms: float = 0.0,
    ) -> None:
        item = {"turn": turn_index, "guard": guard_name, "reason": reason, "input_preview": user_input[:80]}
        self.trace.guard_blocks.append(item)
        self.trace.spans.append(
            SpanEvent(
                turn_index=turn_index,
                kind="guard",
                name=guard_name,
                status="blocked",
                latency_ms=round(latency_ms, 2),
                input_summary={"text": user_input[:80]},
                output_summary={"reason": reason},
            )
        )

    def finalize(
        self,
        *,
        final_state: dict[str, Any],
        tool_calls: list[dict[str, Any]],
        total_latency_ms: float,
        error: str | None = None,
    ) -> TraceRecord:
        self.trace.final_state_summary = extract_tracked_state(final_state)
        self.trace.tool_calls = list(tool_calls)
        self.trace.total_latency_ms = round(total_latency_ms, 2)
        msgs = final_state.get("messages") or []
        if msgs:
            self.trace.final_reply = str(getattr(msgs[-1], "content", msgs[-1]))
        self.trace.error = error
        return self.trace
