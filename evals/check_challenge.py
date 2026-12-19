"""Assess the first decision only. Ambiguous cases have no gold refund category."""
import asyncio
import csv
import json

from glm_benchmark import ROOT, settings
from workflow_benchmark import agent, HumanMessage, MemorySaver, SandboxBackend


async def main():
    assert settings.COMPATIBLE_MODEL == "glm-4-flash"
    samples = json.loads((ROOT / "evals/cases/refund_challenge.json").read_text(encoding="utf8"))
    graph = agent.build_aftersales_graph().compile(checkpointer=MemorySaver())
    rows = []
    for i, (gold, text) in enumerate(samples, 1):
        backend = SandboxBackend()
        opts = dict(thread_id=f"challenge-{i}", user_id="U-1001", model="openai-compatible",
                    evaluation_mode=True, mcp_client=backend)
        msg = HumanMessage(content=f"ORD-20261201-001 杯刷退一件，{text}")
        state = await graph.ainvoke({"messages": [msg]}, {"configurable": opts})
        assert not backend.get_snapshot("ORD-20261201-001")["new_tickets"]
        decision = state.get("reason_code") if state["stage"] == "confirming" else (
            "ASK" if state.get("needs_reason_choice") else "OTHER")
        rows.append(dict(id=i, gold=gold, candidate=state.get("reason_candidate"), decision=decision))
    assert all(r["decision"] in ("ASK", r["gold"]) for r in rows)
    with (ROOT / "docs/refund-challenge.csv").open("w", encoding="utf8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    for ambiguous in (False, True):
        group = [r for r in rows if (r["gold"] == "ASK") == ambiguous]
        print("ambiguous", ambiguous, len(group), "asked", sum(r["decision"] == "ASK" for r in group),
              "matched", sum(r["decision"] == r["gold"] for r in group))


if __name__ == "__main__":
    asyncio.run(main())
