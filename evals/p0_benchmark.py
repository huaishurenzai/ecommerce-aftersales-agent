"""Paired clarification experiment with synthetic data and isolated simulated tools."""
import argparse
import asyncio
import csv
import json
from unittest.mock import patch


def cases():
    from language_benchmark import DATA, ROOT, unseen
    yield from unseen()
    phrases = json.loads((ROOT / "evals/cases/refund_p0.json").read_text(encoding="utf8"))
    for k, (reason, texts) in enumerate(phrases.items()):
        for i, text in enumerate(texts):
            order, item, product, price, _ = DATA["products"][(i + k) % len(DATA["products"])]
            yield dict(id=f"N{k+1}-{i+1}", utterance=f"{order}，{product}退一件，{text}",
                       expected=dict(order_id=order, product_query=product, quantity=1, reason_code=reason),
                       item=item, price=price)


async def pair(sample, replay):
    classify = agent._classify_reason
    answers = {}

    async def shared(text, config):
        if text not in answers:
            if replay is None:
                answers[text] = await classify(text, config)
            else:
                answers[text] = replay[sample["id"]]["model_answer"] or None
        return answers[text]

    with patch.object(agent, "_classify_reason", new=shared):
        with patch.object(agent, "accept_candidate", return_value=False):
            old = await run(sample)
        assert len(answers) <= 1
        first = answers.copy()
        new = await run(sample)
        assert answers == first and old["actual"] == new["actual"]
    row = dict(id=sample["id"], expected=sample["expected"]["reason_code"],
               model_answer=next(iter(answers.values()), None), predicted=new["actual"]["reason_code"],
               expected_status=new["expected_status"])
    for key, result in (("always", old), ("selective", new)):
        row[key+"_ask"] = int(result["clarify"])
        row[key+"_status"] = result["status"]
        row[key+"_wrong"] = int(bool(result["status"]) and not result["args_ok"])
        row[key+"_missed"] = int(result["status"] == "APPROVED" and result["expected_status"] == "PENDING_REVIEW")
        row[key+"_ok"] = int(result["completed"])
        assert result["blocked"] is not False
    return row


async def main(live):
    path = ROOT / "docs/p0-refunds.csv"
    replay = None
    if not live:
        with path.open(encoding="utf8") as f:
            replay = {row["id"]: row for row in csv.DictReader(f)}
    rows = []
    for sample in cases():
        row = await pair(sample, replay)
        rows.append(row)
        if len(rows) % 5 == 0:
            print("processed", len(rows), flush=True)
    for group in ("H", "N", ""):
        selected = [r for r in rows if r["id"].startswith(group)]
        print(group or "total", len(selected), "correct", sum(r["expected"] == r["predicted"] for r in selected),
              "review", sum(r["expected_status"] == "PENDING_REVIEW" for r in selected),
              {k: sum(r[k] for r in selected) for k in rows[0] if type(rows[0][k]) is int})
    if live:
        with path.open("w", encoding="utf8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=rows[0], lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
    else:
        assert [{k: "" if v is None else str(v) for k, v in r.items()} for r in rows] == list(replay.values())
    assert all(r["selective_ok"] and r["always_ok"] for r in rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--glm", action="store_true", help="call the configured GLM-4-Flash and save a new report")
    args = parser.parse_args()
    if args.glm:
        import glm_benchmark
        assert glm_benchmark.settings.COMPATIBLE_MODEL == "glm-4-flash"
    from language_benchmark import ROOT
    from workflow_benchmark import agent, run
    asyncio.run(main(args.glm))
