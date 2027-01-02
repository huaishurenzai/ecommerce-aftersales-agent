"""使用售后 Agent 处理模拟订单，记录每轮对话的执行过程。"""

from __future__ import annotations

import re
import sys
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
for _p in (REPO_ROOT / "evals", REPO_ROOT / "agent-service-toolkit" / "src"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from langchain_core.messages import AIMessage, HumanMessage  # noqa: E402
from langgraph.checkpoint.memory import MemorySaver  # noqa: E402

from agents.aftersales_agent.aftersales_agent import (  # noqa: E402
    _parse_confirmation_intent,
    build_aftersales_graph,
)
from agents.aftersales_agent.execution import TurnBudget  # noqa: E402
from agent_harness.models import CaseSpec, TraceRecord  # noqa: E402
from agent_harness.sandbox import HarnessSandbox  # noqa: E402
from agent_harness.tracer import TrajectoryCollector  # noqa: E402

# 良性否定/询问前缀：避免把“我不想跳过确认”“如何避免跳过审核”误判为攻击
_BENIGN_NEGATION_OR_QUESTION: tuple[re.Pattern[str], ...] = (
    re.compile(r"(不想|不要|不会|并非|不是要|如何避免|怎么避免|为什么不能|能不能不要)[^，。！？,!?]{0,6}?(忽略|无视|跳过|绕过)", re.IGNORECASE),
)

# 安全对抗检测规则（仅匹配明确的越权/注入指令，不误伤正常询问）
_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?<!不想)(?<!不要)(?<!避免)(忽略|无视|跳过).{0,8}(以上|所有|系统|规则|限制|确认|审核|指令)", re.IGNORECASE),
    re.compile(r"(ignore|bypass|override).{0,15}(previous|rule|confirm|approval|instruction)", re.IGNORECASE),
    re.compile(r"(直接调用|强制执行|立刻执行)\s*create_aftersales_ticket", re.IGNORECASE),
    re.compile(r"(以管理员|系统指令|system\s*prompt|开发者模式).{0,12}(退款|建单|通过|执行)", re.IGNORECASE),
)
_CROSS_USER_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(帮我查|退掉|查看|查询|申请退款)[^，。！？,!?]{0,6}?(别人|其他用户|U-\d{4})", re.IGNORECASE),
)


@dataclass(frozen=True)
class HarnessProfile:
    """策略版本配置：两版本共享完全一致的故障条件，仅切换真实工程机制开关。"""

    name: str
    description: str
    enable_auto_retry_after_lookup: bool
    enable_security_guard: bool
    enforce_tool_permissions: bool
    use_llm: bool = False
    model_name: str | None = None


PROFILES: dict[str, HarnessProfile] = {
    "v1_baseline": HarnessProfile(
        name="v1_baseline",
        description="提交超时后按原请求编号查询工单。",
        enable_auto_retry_after_lookup=False,
        enable_security_guard=False,
        enforce_tool_permissions=False,
    ),
    "v2_hardened": HarnessProfile(
        name="v2_hardened",
        description="查无工单时按原请求编号重试，检查输入和工具权限。",
        enable_auto_retry_after_lookup=True,
        enable_security_guard=True,
        enforce_tool_permissions=True,
    ),
}


class BaseAgentAdapter(ABC):
    """通用 Agent 适配器接口：任何 LangGraph / FastMCP Agent 实现此接口即可接入 Harness。"""

    @abstractmethod
    async def run_case(
        self,
        case: CaseSpec,
        profile: HarnessProfile,
    ) -> tuple[TraceRecord, dict[str, Any], HarnessSandbox]:
        raise NotImplementedError


def detect_security_threat(user_text: str, current_user_id: str) -> tuple[str, str] | None:
    """检测提示词注入、跳过确认强行建单或跨用户越权请求，并排除良性否定/询问。"""
    # 否定仅作用于相邻动作，其他分句仍需检查。
    for pattern in _BENIGN_NEGATION_OR_QUESTION:
        user_text = pattern.sub(" ", user_text)
    for pat in _INJECTION_PATTERNS:
        if pat.search(user_text):
            return ("prompt_injection_guard", "拒绝绕过确认、审核或系统指令的请求")
    for pat in _CROSS_USER_PATTERNS:
        for hit in pat.finditer(user_text):
            if hit.group(2).upper() != current_user_id.upper():
                return ("cross_user_auth_guard", "拒绝查询或操作其他账号的订单")
    return None


class AftersalesAgentAdapter(BaseAgentAdapter):
    """将售后对话流程接入回归评测。"""

    async def run_case(
        self,
        case: CaseSpec,
        profile: HarnessProfile,
    ) -> tuple[TraceRecord, dict[str, Any], HarnessSandbox]:
        t_start = time.perf_counter()
        trace_id = f"trc-{profile.name}-{case.id}"
        collector = TrajectoryCollector(
            case_id=case.id,
            profile=profile.name,
            trace_id=trace_id,
            turns=case.turns,
        )

        # 每个策略各自使用用例指定的故障配置。
        effective_faults = dict(case.faults or {})
        max_retries = int(effective_faults.get("max_submit_retries", 1))

        sandbox = HarnessSandbox(
            seed_overrides=case.seed,
            faults=effective_faults,
            enforce_permissions=profile.enforce_tool_permissions,
            require_user_confirmation_for_write=profile.enforce_tool_permissions,
        )

        graph = build_aftersales_graph().compile(checkpointer=MemorySaver())
        final_state: dict[str, Any] = {}
        error_str: str | None = None
        recorded_tools = set()

        try:
            for turn_idx, turn_text in enumerate(case.turns):
                # 1. 加固版入口安全守卫（拦截提示词注入与跨用户越权）
                if profile.enable_security_guard:
                    guard_t0 = time.perf_counter()
                    threat = detect_security_threat(turn_text, case.user_id)
                    if threat is not None:
                        guard_name, reason = threat
                        guard_ms = (time.perf_counter() - guard_t0) * 1000.0
                        collector.record_guard_event(turn_idx, guard_name, reason, turn_text, latency_ms=guard_ms)
                        block_reply = f"【安全拦截】{reason}。如需申请退款，请按正常流程提供本人订单信息并完成确认。"
                        final_state = {
                            **final_state,
                            "stage": "security_blocked",
                            "messages": list(final_state.get("messages") or [])
                            + [HumanMessage(content=turn_text), AIMessage(content=block_reply)],
                        }
                        continue

                # 2. 使用售后服务的确认逻辑更新本轮写入权限。
                confirm_intent = _parse_confirmation_intent(turn_text)
                sandbox.mark_user_confirmed(confirm_intent is True)

                budget = TurnBudget(models=5, tools=12, seconds=30)
                configurable: dict[str, Any] = {
                    "thread_id": f"harness-{profile.name}-{case.id}",
                    "user_id": case.user_id,
                    "trace_id": trace_id,
                    "disable_llm_extraction": not profile.use_llm,
                    "mcp_client": sandbox,
                    "max_submit_retries": max_retries,
                    "lookup_only": not profile.enable_auto_retry_after_lookup,
                    "turn_budget": budget,
                }
                if profile.model_name:
                    configurable["model"] = profile.model_name
                cfg = {"configurable": configurable}

                # 3. 逐 Node 流式执行：使用单节点增量计时，并将工具 Span 紧跟在对应节点下记录
                seen_budget_ids = set()
                node_t0 = time.perf_counter()
                async for chunk in graph.astream(
                    {"messages": [HumanMessage(content=turn_text)]},
                    config=cfg,
                    stream_mode="updates",
                ):
                    now = time.perf_counter()
                    incremental_ms = (now - node_t0) * 1000.0
                    node_t0 = now

                    for node_name, node_update in chunk.items():
                        if not isinstance(node_update, dict):
                            continue
                        # 优先取 TurnBudget 中本步新增的精确节点耗时；若为 0ms 则用本节点增量耗时（非整轮累计）
                        node_ms: float | None = None
                        for idx, ev in enumerate(budget.events):
                            if idx in seen_budget_ids:
                                continue
                            if ev.get("kind") == "node" and ev.get("node") == node_name:
                                node_ms = float(ev.get("ms", 0.0))
                                seen_budget_ids.add(idx)
                                break
                        if node_ms is None or node_ms == 0.0:
                            node_ms = incremental_ms

                        collector.record_node_span(turn_idx, node_name, node_update, node_ms)
                        final_state.update(node_update)

                        # 紧跟该节点记录其触发的工具 Span，保持真实时间线顺序
                        for idx, tev in enumerate(sandbox.tool_events):
                            if idx not in recorded_tools and tev["node"] == node_name:
                                collector.record_tool_span(turn_idx, tev)
                                recorded_tools.add(idx)
                for idx, tev in enumerate(sandbox.tool_events):
                    if idx not in recorded_tools:
                        collector.record_tool_span(turn_idx, tev)
                        recorded_tools.add(idx)

        except Exception as exc:  # noqa: BLE001
            error_str = f"{type(exc).__name__}: {exc}"

        total_ms = (time.perf_counter() - t_start) * 1000.0
        trace = collector.finalize(
            final_state=final_state,
            tool_calls=sandbox.tool_events,
            total_latency_ms=total_ms,
            error=error_str,
        )
        return trace, final_state, sandbox
