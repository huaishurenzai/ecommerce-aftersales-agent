"""第 14 天：电商售后 Agent 回归测试运行器。

特性：
- 每个案例从完全独立的 SandboxBackend 初始数据 + MemorySaver 会话开始，绝不互相污染；
- 支持软断言（Soft Assertions）：单条用例中所有检查项全部执行，报告精确指出哪几条失败及 expected vs actual；
- 默认检查维度：final_stage、recovery_action、reply_contains、ticket_count（新增/总数）、
  ticket（status / refund_amount_cents / quantity / order_item_id / review_required / review_reason）、
  order_quota（reserved / refunded / available）、item_quota（reserved_quantity / reserved_amount_cents / available_quantity）、
  tool_calls（create_count / lookup_count / same_request_id）；
- 支持导出 Markdown 报告（--out-md）与结构化 JSON 报告（--out-json，含完整工具调用记录）。
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "evals"))
sys.path.insert(0, str(REPO_ROOT / "agent-service-toolkit" / "src"))

from langchain_core.messages import HumanMessage  # noqa: E402
from langgraph.checkpoint.memory import MemorySaver  # noqa: E402

from agents.aftersales_agent.aftersales_agent import build_aftersales_graph  # noqa: E402
from sandbox_backend import SandboxBackend  # noqa: E402

CHINA_TZ = timezone(timedelta(hours=8))


@dataclass
class CheckResult:
    name: str
    passed: bool
    expected: Any
    actual: Any
    message: str = ""


@dataclass
class CaseResult:
    case_id: str
    title: str
    category: str
    passed: bool
    elapsed_ms: float
    checks: list[CheckResult] = field(default_factory=list)
    tool_trace: list[dict[str, Any]] = field(default_factory=list)
    final_reply: str = ""
    error: str | None = None

    @property
    def failed_checks(self) -> list[CheckResult]:
        return [c for c in self.checks if not c.passed]


def _check_eq(checks: list[CheckResult], name: str, expected: Any, actual: Any) -> None:
    passed = actual == expected
    msg = "" if passed else f"期望 {expected!r}，实际 {actual!r}"
    checks.append(CheckResult(name=name, passed=passed, expected=expected, actual=actual, message=msg))


def evaluate_expectations(
    case: dict[str, Any],
    final_state: dict[str, Any],
    backend: SandboxBackend,
) -> list[CheckResult]:
    """对单条用例执行全量软断言检查，返回每条检查的明细。"""
    exp = case.get("expected") or {}
    checks: list[CheckResult] = []
    target_order_id = case.get("target_order_id", "ORD-20261201-001")
    snap = backend.get_snapshot(target_order_id) if target_order_id in backend.orders else None
    final_reply = ""
    msgs = final_state.get("messages") or []
    if msgs:
        final_reply = str(getattr(msgs[-1], "content", msgs[-1]))

    if "final_stage" in exp:
        _check_eq(checks, "final_stage", exp["final_stage"], final_state.get("stage"))

    if "recovery_action" in exp:
        _check_eq(checks, "recovery_action", exp["recovery_action"], final_state.get("recovery_action"))

    for idx, needle in enumerate(exp.get("reply_contains") or []):
        ok = needle in final_reply
        checks.append(
            CheckResult(
                name=f"reply_contains[{idx}]",
                passed=ok,
                expected=f"包含 {needle!r}",
                actual=final_reply[:160],
                message="" if ok else f"回复未包含预期片段 {needle!r}",
            )
        )

    if snap is not None:
        new_tickets = snap["new_tickets"]
        all_tickets = snap["all_tickets"]

        if "ticket_count" in exp:
            _check_eq(checks, "ticket_count", int(exp["ticket_count"]), len(new_tickets))

        if "total_ticket_count" in exp:
            _check_eq(checks, "total_ticket_count", int(exp["total_ticket_count"]), len(all_tickets))

        if "ticket" in exp and isinstance(exp["ticket"], dict):
            t_exp = exp["ticket"]
            latest = new_tickets[-1] if new_tickets else None
            if latest is None:
                checks.append(
                    CheckResult(
                        name="ticket.exists",
                        passed=False,
                        expected="至少存在 1 张新增工单",
                        actual="0 张新增工单",
                        message="期望校验新增工单字段，但数据库无新增工单",
                    )
                )
            else:
                field_map = {
                    "status": "status",
                    "refund_amount_cents": "refundAmountCents",
                    "quantity": "quantity",
                    "order_item_id": "orderItemId",
                    "review_required": "reviewRequired",
                }
                for k, dto_key in field_map.items():
                    if k in t_exp:
                        _check_eq(checks, f"ticket.{k}", t_exp[k], latest.get(dto_key))
                if "review_reason_contains" in t_exp:
                    needles = t_exp["review_reason_contains"]
                    if isinstance(needles, str):
                        needles = [needles]
                    actual_reason = str(latest.get("reviewReason") or "")
                    for idx_r, needle in enumerate(needles):
                        ok = needle in actual_reason
                        checks.append(
                            CheckResult(
                                name=f"ticket.review_reason_contains[{idx_r}]" if len(needles) > 1 else "ticket.review_reason_contains",
                                passed=ok,
                                expected=f"包含 {needle!r}",
                                actual=actual_reason,
                                message="" if ok else f"审核原因 {actual_reason!r} 未包含 {needle!r}",
                            )
                        )

        if "order_quota" in exp and isinstance(exp["order_quota"], dict):
            order = snap["order"]
            q_map = {
                "reserved_amount_cents": "reservedAmountCents",
                "refunded_amount_cents": "refundedAmountCents",
                "available_amount_cents": "availableAmountCents",
            }
            for k, dto_key in q_map.items():
                if k in exp["order_quota"]:
                    _check_eq(checks, f"order_quota.{k}", exp["order_quota"][k], order.get(dto_key))

        if "item_quota" in exp and isinstance(exp["item_quota"], dict):
            iq_exp = exp["item_quota"]
            iid = iq_exp["order_item_id"]
            item = next((i for i in snap["order"]["items"] if i["orderItemId"] == iid), None)
            if item is None:
                checks.append(
                    CheckResult(
                        name=f"item_quota[{iid}].exists",
                        passed=False,
                        expected=f"存在明细 {iid}",
                        actual=None,
                        message=f"订单 {target_order_id} 中未找到明细 {iid}",
                    )
                )
            else:
                iq_map = {
                    "reserved_quantity": "reservedQuantity",
                    "reserved_amount_cents": "reservedAmountCents",
                    "available_quantity": "availableQuantity",
                    "available_amount_cents": "availableAmountCents",
                }
                for k, dto_key in iq_map.items():
                    if k in iq_exp:
                        _check_eq(checks, f"item_quota[{iid}].{k}", iq_exp[k], item.get(dto_key))

    if "tool_calls" in exp and isinstance(exp["tool_calls"], dict):
        tc_exp = exp["tool_calls"]
        creates = [t for t in backend.tool_trace if t["tool"] == "create_aftersales_ticket"]
        lookups = [t for t in backend.tool_trace if t["tool"] == "get_ticket_by_request_id"]
        if "create_count" in tc_exp:
            _check_eq(checks, "tool_calls.create_count", int(tc_exp["create_count"]), len(creates))
        if "lookup_count" in tc_exp:
            _check_eq(checks, "tool_calls.lookup_count", int(tc_exp["lookup_count"]), len(lookups))
        if tc_exp.get("same_request_id") is True:
            rids = {
                str(t["arguments"].get("request_id"))
                for t in creates + lookups
                if t["arguments"].get("request_id")
            }
            _check_eq(checks, "tool_calls.same_request_id", 1, len(rids))

    return checks


async def run_case(
    case: dict[str, Any],
    *,
    use_llm: bool = False,
    model_name: str | None = None,
) -> CaseResult:
    case_id = case["id"]
    title = case.get("title", case_id)
    category = case.get("category", "general")
    t0 = time.perf_counter()

    backend = SandboxBackend(
        seed_overrides=case.get("seed"),
        faults=case.get("faults"),
    )
    graph = build_aftersales_graph().compile(checkpointer=MemorySaver())
    configurable: dict[str, Any] = {
        "thread_id": f"eval-{case_id}",
        "user_id": case.get("user_id", "U-1001"),
        "trace_id": f"trc-eval-{case_id}",
        "disable_llm_extraction": not use_llm,
        "mcp_client": backend,
        "max_submit_retries": int((case.get("faults") or {}).get("max_submit_retries", 1)),
    }
    if model_name:
        configurable["model"] = model_name
    cfg = {"configurable": configurable}

    try:
        final_state: dict[str, Any] = {}
        for turn in case["turns"]:
            final_state = await graph.ainvoke({"messages": [HumanMessage(content=turn)]}, config=cfg)
        checks = evaluate_expectations(case, final_state, backend)
        msgs = final_state.get("messages") or []
        final_reply = str(getattr(msgs[-1], "content", msgs[-1])) if msgs else ""
        passed = all(c.passed for c in checks)
        return CaseResult(
            case_id=case_id,
            title=title,
            category=category,
            passed=passed,
            elapsed_ms=(time.perf_counter() - t0) * 1000,
            checks=checks,
            tool_trace=backend.tool_trace,
            final_reply=final_reply,
        )
    except Exception as exc:  # noqa: BLE001
        return CaseResult(
            case_id=case_id,
            title=title,
            category=category,
            passed=False,
            elapsed_ms=(time.perf_counter() - t0) * 1000,
            checks=[
                CheckResult(
                    name="runtime.exception",
                    passed=False,
                    expected="无异常",
                    actual=f"{type(exc).__name__}: {exc}",
                    message=str(exc),
                )
            ],
            tool_trace=backend.tool_trace,
            error=f"{type(exc).__name__}: {exc}",
        )


def render_markdown_report(
    results: list[CaseResult],
    *,
    case_files: list[str],
    use_llm: bool,
) -> str:
    total = len(results)
    passed = sum(1 for r in results if r.passed)
    failed = total - passed
    now_str = datetime.now(CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S %z")
    mode = "real-llm" if use_llm else "deterministic-rule (disable_llm_extraction=True)"

    lines = [
        "# 电商售后 Agent 回归测试报告",
        "",
        f"- **运行时间**：{now_str}",
        f"- **运行模式**：`{mode}`",
        f"- **用例文件**：{', '.join(f'`{f}`' for f in case_files)}",
        f"- **总计**：{total} 条 | **通过**：{passed} 条 | **失败**：{failed} 条",
        "",
        "## 一、汇总表",
        "",
        "| 用例 ID | 分类 | 标题 | 检查通过/总数 | 耗时 | 结果 | 失败检查项 |",
        "| :--- | :--- | :--- | :---: | :---: | :---: | :--- |",
    ]

    for r in results:
        ok_cnt = sum(1 for c in r.checks if c.passed)
        status = "PASS" if r.passed else "FAIL"
        fail_names = ", ".join(f"`{c.name}`" for c in r.failed_checks) if r.failed_checks else "—"
        lines.append(
            f"| `{r.case_id}` | {r.category} | {r.title} | {ok_cnt}/{len(r.checks)} | {r.elapsed_ms:.1f} ms | **{status}** | {fail_names} |"
        )

    failed_results = [r for r in results if not r.passed]
    lines.extend(["", "## 二、失败明细", ""])
    if not failed_results:
        lines.append("本次运行无失败用例，所有断言检查均通过。")
    else:
        for r in failed_results:
            lines.append(f"### `{r.case_id}` — {r.title}")
            lines.append("")
            lines.append("| 失败检查项 | 期望值 | 实际值 | 说明 |")
            lines.append("| :--- | :--- | :--- | :--- |")
            for c in r.failed_checks:
                exp_s = str(c.expected).replace("\n", " ")
                act_s = str(c.actual).replace("\n", " ")
                msg_s = c.message.replace("\n", " ")
                lines.append(f"| `{c.name}` | `{exp_s}` | `{act_s}` | {msg_s} |")
            lines.append("")

    return "\n".join(lines) + "\n"


def load_cases(
    paths: list[Path],
    *,
    split: str | None = None,
    case_id: str | None = None,
    category: str | None = None,
) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    for p in paths:
        data = json.loads(p.read_text(encoding="utf-8"))
        items = data["cases"] if isinstance(data, dict) else data
        for item in items:
            if split and item.get("split", "core") != split:
                continue
            if case_id and item["id"] != case_id:
                continue
            if category and item.get("category") != category:
                continue
            cases.append(item)
    return cases


async def run_suite(
    case_paths: list[Path],
    *,
    split: str | None = None,
    case_id: str | None = None,
    category: str | None = None,
    use_llm: bool = False,
    model_name: str | None = None,
) -> list[CaseResult]:
    cases = load_cases(case_paths, split=split, case_id=case_id, category=category)
    results: list[CaseResult] = []
    for case in cases:
        results.append(await run_case(case, use_llm=use_llm, model_name=model_name))
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Day 14 电商售后 Agent 回归测试运行器")
    parser.add_argument(
        "--cases",
        nargs="+",
        type=Path,
        default=[REPO_ROOT / "evals" / "cases" / "day14_core.json"],
        help="一个或多个用例 JSON 文件路径",
    )
    parser.add_argument("--split", default=None, help="按 split 过滤（例如 core / dev / holdout）")
    parser.add_argument("--case-id", default=None, help="仅运行指定 ID 的单条用例")
    parser.add_argument("--category", default=None, help="按 category 过滤（例如 ambiguity / review / timeout_retry）")
    parser.add_argument("--use-llm", action="store_true", help="开启真实 LLM 槽位抽取（默认确定性规则模式）")
    parser.add_argument("--model", default=None, help="配合 --use-llm 指定模型名称（默认使用 settings.DEFAULT_MODEL）")
    parser.add_argument("--out-md", type=Path, default=None, help="输出 Markdown 报告路径")
    parser.add_argument("--out-json", type=Path, default=None, help="输出 JSON 报告路径（含工具调用记录）")
    args = parser.parse_args()

    results = asyncio.run(
        run_suite(
            args.cases,
            split=args.split,
            case_id=args.case_id,
            category=args.category,
            use_llm=args.use_llm,
            model_name=args.model,
        )
    )
    if not results:
        print("[WARN] 未匹配到任何用例。")
        return 1

    for r in results:
        ok_cnt = sum(1 for c in r.checks if c.passed)
        tag = "PASS" if r.passed else "FAIL"
        print(f"[{tag}] {r.case_id} ({ok_cnt}/{len(r.checks)} checks, {r.elapsed_ms:.1f}ms) - {r.title}")
        for c in r.failed_checks:
            print(f"       -> FAIL {c.name}: expected={c.expected!r} actual={c.actual!r}")

    passed_cnt = sum(1 for r in results if r.passed)
    print(f"\nSummary: {passed_cnt}/{len(results)} passed, {len(results) - passed_cnt} failed.")

    if args.out_md:
        args.out_md.parent.mkdir(parents=True, exist_ok=True)
        md = render_markdown_report(
            results,
            case_files=[str(p) for p in args.cases],
            use_llm=args.use_llm,
        )
        args.out_md.write_text(md, encoding="utf-8")
        print(f"Markdown report saved to: {args.out_md}")

    if args.out_json:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "generatedAt": datetime.now(CHINA_TZ).isoformat(),
            "useLlm": args.use_llm,
            "model": args.model,
            "total": len(results),
            "passed": passed_cnt,
            "failed": len(results) - passed_cnt,
            "results": [asdict(r) for r in results],
        }
        args.out_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"JSON report saved to: {args.out_json}")

    return 0 if passed_cnt == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
