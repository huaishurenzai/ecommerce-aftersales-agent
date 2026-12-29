"""Measure policy selection with matched prompts and independent timings for each arm."""
import asyncio
import csv
import math
import time

from glm_benchmark import ROOT
from compare_flash import Usage
from policy_holdout import QUESTIONS
from policy_eval import RULES
from agents.aftersales_agent import inquiry


async def main():
    rows = []
    for gold, questions in QUESTIONS.items():
        for question in questions:
            order = ("all", "filtered") if len(rows) % 4 else ("filtered", "all")
            for arm in order:
                usage = Usage()
                config = {"configurable": {"model": "openai-compatible"}, "callbacks": [usage]}
                config["configurable"]["policy_pool"] = arm
                start = time.perf_counter()
                _, refs, mode = await inquiry.answer_policy(question, RULES, config)
                ms = round((time.perf_counter() - start) * 1000)
                assert mode not in ("unavailable", "fallback"), (arm, question, mode)
                assert len(usage.calls) == int(mode in ("directory","model"))
                rows.append(dict(question=question, gold=gold, arm=arm, mode=mode,
                                 selected="|".join(ref["id"] for ref in refs), ms=ms,
                                 input_tokens=sum(c["input_tokens"] for c in usage.calls),
                                 total_tokens=sum(c["total_tokens"] for c in usage.calls)))
            print(len(rows)//2, flush=True)
    assert len(rows) == 104
    with (ROOT / "docs/policy-cost.csv").open("w", encoding="utf8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    for arm in ("all","filtered"):
        group = [r for r in rows if r["arm"] == arm]
        times = sorted(r["ms"] for r in group)
        print(arm, "exact", sum(r["selected"]==r["gold"] for r in group),
              "refused", sum(not r["selected"] and r["gold"]=="unknown" for r in group),
              "false refusals", sum(not r["selected"] and r["gold"]!="unknown" for r in group),
              "mean input", sum(r["input_tokens"] for r in group)/len(group),
              "mean total", sum(r["total_tokens"] for r in group)/len(group),
              "p95", times[math.ceil(.95*len(group))-1])


if __name__ == "__main__":
    asyncio.run(main())
