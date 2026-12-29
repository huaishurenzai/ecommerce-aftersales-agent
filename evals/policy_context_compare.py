"""Compare clause pools while keeping deterministic policy routing unchanged."""
import asyncio
import csv

from glm_benchmark import ROOT
from policy_holdout import QUESTIONS
from policy_eval import RULES
from agents.aftersales_agent import inquiry


async def main():
    rag = inquiry.policy_rag
    cfg = {"configurable": {"model": "openai-compatible"}}
    rows = []
    for gold, questions in QUESTIONS.items():
        for question in questions:
            row = dict(question=question, gold=gold)
            keys = rag.candidates(question)
            shared = len(keys) > 3 or rag.weak_match(question, keys)
            for arm in (("all", "normal") if len(rows)%2 else ("normal", "all")):
                if shared and "answer" in row:
                    row[arm] = row["answer"]
                    continue
                cfg["configurable"]["policy_pool"] = "all" if arm == "all" else "filtered"
                _, refs, mode = await inquiry.answer_policy(question, RULES, cfg)
                if mode in ("fallback", "unavailable"):
                    raise RuntimeError((question, mode))
                row[arm] = "|".join(r["id"] for r in refs)
                if mode not in ("directory", "model"):
                    shared = True
                row["answer"] = row[arm]
            row.pop("answer")
            row["same_input"] = int(shared)
            rows.append(row)
            print(len(rows), row["normal"], row["all"], flush=True)
    assert len(rows) == 52
    for arm in ("normal", "all"):
        print(arm, "exact", sum(r[arm]==r["gold"] for r in rows),
              "false refusals", sum(not r[arm] and r["gold"]!="unknown" for r in rows),
              "correct refusals", sum(not r[arm] and r["gold"]=="unknown" for r in rows))
    with (ROOT/"docs/policy-context-compare.csv").open("w",encoding="utf8",newline="") as f:
        writer = csv.DictWriter(f,fieldnames=["question","gold","normal","all","same_input"],lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    asyncio.run(main())
