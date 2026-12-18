"""Evaluate raw model fields independently of rule-based extraction."""
import asyncio
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "agent-service-toolkit/src"))
from agents.aftersales_agent.aftersales_agent import _llm_extract_slots

DATA = json.loads((HERE / "cases/refund_language.json").read_text(encoding="utf8"))


def samples():
    for i, (order, item, product, price, available) in enumerate(DATA["products"]):
        for k, (reason, texts) in enumerate(DATA["reasons"].items()):
            for j, text in enumerate(texts):
                qty = 1 + (j + i + k) % available
                number = str(qty) if j % 2 == 0 else ("一" if qty == 1 else "两")
                utterance = DATA["patterns"][j].format(order=order, product=product, number=number, text=text)
                yield {"id": f"P{i+1}R{k+1}V{j+1}", "utterance": utterance,
                       "expected": dict(order_id=order, product_query=product,
                                        quantity=qty, reason_code=reason),
                       "item": item, "price": price, "reason_text": text, "variant": j}


def unseen():
    phrases = json.loads((HERE / "cases/refund_unseen.json").read_text(encoding="utf8"))
    for k, (reason, texts) in enumerate(phrases.items()):
        for i, text in enumerate(texts):
            order, item, product, price, _ = DATA["products"][(i+k) % len(DATA["products"])]
            yield dict(id=f"H{k+1}-{i+1}", utterance=f"{order}，{product}退一件，{text}",
                       expected=dict(order_id=order, product_query=product, quantity=1, reason_code=reason),
                       item=item, price=price, reason_text=text, variant="unseen")


async def main():
    rows = []
    config = {"configurable": {"model": "openai-compatible", "evaluation_mode": True}}
    out = ROOT / ".local/language-results.jsonl"
    out.parent.mkdir(exist_ok=True)
    with out.open("w", encoding="utf8") as f:
        for sample in samples():
            actual = await _llm_extract_slots(sample["utterance"], {}, config)
            def norm(v):
                return "".join(v.split()).casefold() if isinstance(v, str) else v
            hits = {k: type(actual.get(k)) is type(v) and norm(actual.get(k)) == norm(v)
                    for k, v in sample["expected"].items()}
            rows.append(hits)
            print(json.dumps({**sample, "actual": actual, "hits": hits}, ensure_ascii=False), file=f, flush=True)
            if len(rows) % 10 == 0:
                print(len(rows), {k: sum(r[k] for r in rows) for k in hits}, flush=True)
    print("exact", sum(all(r.values()) for r in rows))


if __name__ == "__main__":
    asyncio.run(main())
