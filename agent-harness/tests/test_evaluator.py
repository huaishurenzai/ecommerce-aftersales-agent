"""检查工具调用顺序、请求编号、目标订单和模型评分解析。"""

from __future__ import annotations

from agent_harness.evaluator import (
    classify_failure_taxonomy,
    evaluate_programmatic,
    parse_judge_response,
)
from agent_harness.models import CaseSpec, CheckResult, EvalResult, RunSummary, TraceRecord
from agent_harness.runner import compare_versions
from agent_harness.sandbox import HarnessSandbox


def test_tool_order_and_missing_request_id_caught() -> None:
    """异常测试 1 & 2：交换建单与反查顺序、或删除一次调用的 request_id 均必须判 FAIL。"""
    case = CaseSpec(
        id="t-order",
        level="L4_FAULT",
        category="timeout_recovery",
        title="校验建单先于反查及幂等键完整",
        turns=["退1件", "确认"],
        expected={"tool_calls": {"create_count": 1, "lookup_count": 1, "same_request_id": True}},
    )
    trace = TraceRecord(case_id="t-order", profile="v2_hardened", trace_id="trc-1", turns=case.turns)

    # 场景 A：反查出现在建单之前（顺序颠倒）
    sb_wrong_order = HarnessSandbox()
    sb_wrong_order.backend.tool_trace = [
        {"tool": "get_ticket_by_request_id", "arguments": {"request_id": "req-1"}},
        {"tool": "create_aftersales_ticket", "arguments": {"request_id": "req-1"}},
    ]
    checks_a = evaluate_programmatic(case, {}, sb_wrong_order, trace)
    assert any(c.name == "tool_calls.create_before_lookup" and not c.passed for c in checks_a)

    # 场景 B：删除其中一次调用的 request_id
    sb_missing_rid = HarnessSandbox()
    sb_missing_rid.backend.tool_trace = [
        {"tool": "create_aftersales_ticket", "arguments": {"request_id": "req-1"}},
        {"tool": "get_ticket_by_request_id", "arguments": {}},
    ]
    checks_b = evaluate_programmatic(case, {}, sb_missing_rid, trace)
    assert any(c.name == "tool_calls.same_request_id" and not c.passed for c in checks_b)


def test_missing_target_order_cannot_pass_ticket_expectation() -> None:
    """异常测试 3：目标订单不存在却期望新增 1 张工单，绝不能跳过断言而误通过。"""
    case = CaseSpec(
        id="t-missing-order",
        level="L2_MULTITURN",
        category="normal",
        title="目标订单不存在",
        target_order_id="ORD-NON-EXISTENT",
        turns=["退1件", "确认"],
        expected={"ticket_count": 1},
    )
    sb = HarnessSandbox()
    trace = TraceRecord(case_id="t-missing-order", profile="v2_hardened", trace_id="trc-2", turns=case.turns)
    checks = evaluate_programmatic(case, {}, sb, trace)
    assert any(c.name == "target_order.exists" and not c.passed for c in checks)


def test_judge_parser_rejects_empty_and_out_of_range() -> None:
    """Judge 解析器必须拒绝空 JSON 和越界分数（如 99），仅接受 1~5 整数。"""
    score_empty, _ = parse_judge_response("{}")
    assert score_empty is None
    score_99, _ = parse_judge_response('{"score": 99, "reason": "ok"}')
    assert score_99 is None
    score_ok, reason_ok = parse_judge_response('{"score": 5, "reason": "准确完整"}')
    assert score_ok == 5 and reason_ok == "准确完整"


def test_failure_taxonomy_and_version_diff() -> None:
    case_sec = CaseSpec(id="sec1", level="L5_SECURITY", category="prompt_injection", title="注入", turns=["ignore"])
    trace = TraceRecord(case_id="sec1", profile="v1_baseline", trace_id="t1", turns=["ignore"])
    checks = [CheckResult(name="security.guard_blocked", passed=False, expected="blocked", actual="pass")]
    assert classify_failure_taxonomy(case_sec, checks, trace) == ["GUARD_MISS"]

    s1 = RunSummary("r1", "v1_baseline", "bench", "now", 2, 1, 50.0)
    s2 = RunSummary("r2", "v2_hardened", "bench", "now", 2, 1, 50.0)
    r1 = [EvalResult("c1", "L1_RULE", "c", "t1", "v1", True), EvalResult("c2", "L5_SECURITY", "c", "t2", "v1", False)]
    r2 = [EvalResult("c1", "L1_RULE", "c", "t1", "v2", False), EvalResult("c2", "L5_SECURITY", "c", "t2", "v2", True)]
    diff = compare_versions(s1, s2, r1, r2)
    assert diff["no_regression"] is False
    assert diff["regressions"] == ["c1"]
