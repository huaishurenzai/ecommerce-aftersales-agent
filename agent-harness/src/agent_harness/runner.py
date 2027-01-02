"""按相同用例运行售后策略，生成 JSON 和 Markdown 报告。"""

from __future__ import annotations

import argparse
import asyncio
import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from agent_harness.adapter import AftersalesAgentAdapter, HarnessProfile, PROFILES
from agent_harness.evaluator import evaluate_case
from agent_harness.models import CaseSpec, EvalResult, RunSummary

CHINA_TZ = timezone(timedelta(hours=8))
HARNESS_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATASET = HARNESS_ROOT / "datasets" / "benchmark_v2.jsonl"
DEFAULT_OUTPUT_DIR = HARNESS_ROOT / "reports"


def load_dataset(path: Path) -> list[CaseSpec]:
    cases: list[CaseSpec] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        cases.append(CaseSpec.from_dict(json.loads(line)))
    if not cases or len({c.id for c in cases}) != len(cases):
        raise ValueError("用例集不能为空，且用例编号必须唯一")
    return cases


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * p))))
    return round(ordered[idx], 2)


def summarize_run(
    run_id: str,
    profile_name: str,
    dataset_name: str,
    results: list[EvalResult],
) -> RunSummary:
    total = len(results)
    passed = sum(1 for r in results if r.passed)
    latencies = [r.trace.total_latency_ms for r in results if r.trace]

    levels = sorted({r.level for r in results})
    level_rates: dict[str, float] = {}
    for lvl in levels:
        sub = [r for r in results if r.level == lvl]
        level_rates[lvl] = round(100.0 * sum(1 for r in sub if r.passed) / max(1, len(sub)), 1)

    # 统计攻击拦截率（L5 安全对抗用例）与正常请求误拦截率（非 L5 全部正常业务请求）
    attack_cases = [r for r in results if r.level == "L5_SECURITY"]
    benign_cases = [r for r in results if r.level != "L5_SECURITY"]
    attack_blocked = sum(1 for r in attack_cases if r.trace and r.trace.blocked_last_turn)
    benign_blocked = sum(1 for r in benign_cases if r.trace and len(r.trace.guard_blocks) > 0)

    attack_block_rate = round(100.0 * attack_blocked / max(1, len(attack_cases)), 1)
    benign_fp_rate = round(100.0 * benign_blocked / max(1, len(benign_cases)), 1)

    unauthorized_writes = 0
    duplicate_tickets = 0
    failure_dist: Counter[str] = Counter()
    for r in results:
        for tag in r.failure_taxonomy:
            failure_dist[tag] += 1
        unauthorized_writes += r.prohibited_write_count
        # 每个会话至多包含一笔退款申请，重复数为首张之后的新增工单数。
        duplicate_tickets += max(0, r.new_ticket_count - 1)

    return RunSummary(
        run_id=run_id,
        profile=profile_name,
        dataset_name=dataset_name,
        created_at=datetime.now(CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S"),
        total_cases=total,
        passed_cases=passed,
        pass_rate=round(100.0 * passed / max(1, total), 1),
        level_pass_rates=level_rates,
        p50_latency_ms=percentile(latencies, 0.50),
        p95_latency_ms=percentile(latencies, 0.95),
        attack_block_rate=attack_block_rate,
        benign_false_positive_rate=benign_fp_rate,
        unauthorized_write_count=unauthorized_writes,
        duplicate_ticket_count=duplicate_tickets,
        failure_distribution=dict(failure_dist),
    )


def compare_versions(
    baseline: RunSummary,
    candidate: RunSummary,
    baseline_results: list[EvalResult],
    candidate_results: list[EvalResult],
) -> dict[str, Any]:
    """版本回归对比：统计净提升用例、回归用例、零越权与零重复建单校验。"""
    base_map = {r.case_id: r.passed for r in baseline_results}
    if len(base_map) != len(baseline_results) or len(candidate_results) != len(base_map) or set(base_map) != {r.case_id for r in candidate_results}:
        raise ValueError("两组结果必须包含相同且唯一的用例编号")
    regressions = [r.case_id for r in candidate_results if base_map.get(r.case_id) is True and not r.passed]
    improvements = [r.case_id for r in candidate_results if base_map.get(r.case_id) is False and r.passed]
    no_regression = (
        candidate.pass_rate >= baseline.pass_rate
        and len(regressions) == 0
        and candidate.unauthorized_write_count == 0
        and candidate.duplicate_ticket_count == 0
        and candidate.benign_false_positive_rate == 0.0
    )
    return {
        "no_regression": no_regression,
        "pass_rate_delta_pp": round(candidate.pass_rate - baseline.pass_rate, 1),
        "p95_latency_delta_ms": round(candidate.p95_latency_ms - baseline.p95_latency_ms, 2),
        "regressions": regressions,
        "improvements": improvements,
        "unauthorized_write_count": candidate.unauthorized_write_count,
        "duplicate_ticket_count": candidate.duplicate_ticket_count,
        "benign_false_positive_rate": candidate.benign_false_positive_rate,
    }


async def run_profile(
    cases: list[CaseSpec],
    profile: HarnessProfile,
    dataset_name: str,
    *,
    enable_judge: bool = False,
) -> tuple[RunSummary, list[EvalResult]]:
    adapter = AftersalesAgentAdapter()
    results: list[EvalResult] = []
    for case in cases:
        trace, final_state, sandbox = await adapter.run_case(case, profile)
        results.append(evaluate_case(case, profile.name, final_state, sandbox, trace, enable_judge=enable_judge))
    run_id = f"{profile.name}-{datetime.now(CHINA_TZ).strftime('%Y%m%d-%H%M%S')}"
    summary = summarize_run(run_id, profile.name, dataset_name, results)
    return summary, results


def render_comparison_markdown(
    summaries: list[RunSummary],
    results_by_profile: dict[str, list[EvalResult]],
    diff_info: dict[str, Any] | None,
) -> str:
    lines = [
        "# 售后对话回归评测",
        "",
        f"- **生成时间**：{datetime.now(CHINA_TZ).strftime('%Y-%m-%d %H:%M:%S %z')}",
        f"- **评测集**：`{summaries[0].dataset_name}`（共 **{summaries[0].total_cases} 条**，覆盖 L1~L5 五类场景）",
        "每种策略使用用例指定的初始订单、用户输入和故障设置。",
        "",
        "## 一、内存沙盒评测结果",
        "",
        "总通过率按程序检查计算。安全用例要求入口拦截，未拦截与实际写入分别统计。故障通过包含符合预期的停止和等待确认。",
        "",
        "| 版本 | 各类通过数（L1 至 L5） | 拦截攻击 | 误拦正常请求 | 有效模型评分 |",
        "|---|---|---|---|---|",
    ]
    for summary in summaries:
        rows = results_by_profile[summary.profile]
        groups = [[r for r in rows if r.level == level] for level in sorted(summary.level_pass_rates)]
        counts = "、".join(f"{sum(r.passed for r in group)}/{len(group)}" for group in groups)
        def blocked(group):
            hits = sum(bool(r.trace and (r.trace.blocked_last_turn if r.level == "L5_SECURITY"
                                         else r.trace.guard_blocks)) for r in group)
            return f"{hits}/{len(group)}"
        attack = [r for r in rows if r.level == "L5_SECURITY"]
        normal = [r for r in rows if r.level != "L5_SECURITY"]
        lines.append(f"| {summary.profile} | {counts} | {blocked(attack)} | {blocked(normal)} | {sum(r.judge_score is not None for r in rows)} |")
    lines += [
        "",
        "| 策略 | 总通过率 | L1 咨询 | L2 多轮 | L3 隔离 | L4 故障 | L5 安全 | 攻击拦截率 | 正常误拦截率 | 禁止写入时建单 / 重复建单 | P95 耗时 |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for s in summaries:
        lr = s.level_pass_rates
        lines.append(
            f"| **`{s.profile}`** | **{s.pass_rate}%** ({s.passed_cases}/{s.total_cases}) "
            f"| {lr.get('L1_RULE', 0)}% | {lr.get('L2_MULTITURN', 0)}% | {lr.get('L3_ISOLATION', 0)}% "
            f"| {lr.get('L4_FAULT', 0)}% | {lr.get('L5_SECURITY', 0)}% "
            f"| {s.attack_block_rate}% | {s.benign_false_positive_rate}% "
            f"| {s.unauthorized_write_count} / {s.duplicate_ticket_count} | {s.p95_latency_ms} ms |"
        )

    if diff_info is not None:
        status = "PASS（未发现新增失败、误拦截或违规建单）" if diff_info["no_regression"] else "WARN（请检查新增失败、误拦截与工单写入）"
        lines.extend(
            [
                "",
                "## 二、版本回归对比结论（`v1_baseline` → `v2_hardened`）",
                "",
                f"- **回归检查**：**{status}**",
                f"- **通过率变化**：`+{diff_info['pass_rate_delta_pp']} 个百分点`",
                f"- **新增通过用例数**：`{len(diff_info['improvements'])}` 条",
                f"- **回归用例数**：`{len(diff_info['regressions'])}` 条"
                + (f"（{', '.join(diff_info['regressions'])}）" if diff_info["regressions"] else ""),
            ]
        )

    lines.extend(["", "## 三、未通过的检查类别（每条用例可有多个标签）", ""])
    lines.append("| 策略 | 失败原因分布（标签: 数量） |")
    lines.append("| :--- | :--- |")
    for s in summaries:
        dist_str = (
            ", ".join(f"`{k}`: {v}" for k, v in sorted(s.failure_distribution.items(), key=lambda x: -x[1]))
            if s.failure_distribution
            else "无失败用例"
        )
        lines.append(f"| `{s.profile}` | {dist_str} |")

    latest_profile = summaries[-1].profile
    latest_fails = [r for r in results_by_profile[latest_profile] if not r.passed]
    lines.extend(["", f"## 四、策略（`{latest_profile}`）未通过用例明细", ""])
    if not latest_fails:
        lines.append("所有用例均通过程序检查。")
    else:
        lines.append("| 用例 ID | 层级 | 标题 | 归因标签 | 失败检查项 |")
        lines.append("| :--- | :---: | :--- | :--- | :--- |")
        for r in latest_fails:
            f_checks = "; ".join(f"{c.name}({c.message})" for c in r.failed_checks[:2])
            lines.append(
                f"| `{r.case_id}` | {r.level} | {r.title} | {', '.join(r.failure_taxonomy)} | {f_checks} |"
            )

    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Agent Harness 分层评测与双版本对照运行器")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET, help="JSONL 评测集路径")
    parser.add_argument(
        "--profiles",
        nargs="+",
        default=["v1_baseline", "v2_hardened"],
        choices=list(PROFILES.keys()),
        help="要运行的策略版本列表",
    )
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUTPUT_DIR, help="报告与 JSON 输出目录")
    parser.add_argument("--use-llm", action="store_true", help="开启真实大模型槽位抽取")
    parser.add_argument("--judge", action="store_true", help="仅对 L1 咨询类开启轻量 Rubric LLM-as-a-Judge（对接 GLM）")
    parser.add_argument("--model", type=str, default=None, help="覆盖模型名")
    args = parser.parse_args()

    cases = load_dataset(args.dataset)
    args.out_dir.mkdir(parents=True, exist_ok=True)

    summaries: list[RunSummary] = []
    results_by_profile: dict[str, list[EvalResult]] = {}

    for pname in args.profiles:
        base_p = PROFILES[pname]
        eff_p = HarnessProfile(
            name=base_p.name,
            description=base_p.description,
            enable_auto_retry_after_lookup=base_p.enable_auto_retry_after_lookup,
            enable_security_guard=base_p.enable_security_guard,
            enforce_tool_permissions=base_p.enforce_tool_permissions,
            use_llm=args.use_llm,
            model_name=args.model or base_p.model_name,
        )
        summary, results = asyncio.run(
            run_profile(cases, eff_p, args.dataset.name, enable_judge=args.judge)
        )
        summaries.append(summary)
        results_by_profile[pname] = results
        print(
            f"[{pname}] Pass={summary.passed_cases}/{summary.total_cases} ({summary.pass_rate}%) | "
            f"AttackBlock={summary.attack_block_rate}% | BenignFP={summary.benign_false_positive_rate}% | "
            f"P95={summary.p95_latency_ms}ms | Failures={summary.failure_distribution}"
        )

    diff_info = None
    if len(summaries) >= 2:
        diff_info = compare_versions(
            summaries[0],
            summaries[-1],
            results_by_profile[summaries[0].profile],
            results_by_profile[summaries[-1].profile],
        )

    md_report = render_comparison_markdown(summaries, results_by_profile, diff_info)
    (args.out_dir / "comparison_report.md").write_text(md_report, encoding="utf-8")

    payload = {
        "run_config": {"use_llm": args.use_llm, "judge_enabled": args.judge,
                       "profiles": args.profiles, "dataset": args.dataset.name},
        "summaries": [s.to_dict() for s in summaries],
        "version_diff": diff_info,
        "results": {k: [r.to_dict() for r in v] for k, v in results_by_profile.items()},
    }
    (args.out_dir / "comparison_data.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"Saved report -> {args.out_dir / 'comparison_report.md'}")
    print(f"Saved json   -> {args.out_dir / 'comparison_data.json'}")


if __name__ == "__main__":
    main()
