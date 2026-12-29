"""Summarize recorded GLM workflow costs without issuing API requests."""
import csv
from math import ceil
from pathlib import Path


def summarize(rows):
    for kind, name in (("refund", "退款"), ("query", "咨询")):
        for called in (True, False):
            group = [r for r in rows if r["kind"] == kind and r["mode"] == "hybrid"
                     and (int(r["calls"]) > 0) == called]
            if not group:
                continue
            times = sorted(int(r["ms"]) for r in group)
            tokens = sum(int(r["tokens"]) for r in group)
            calls = sum(int(r["calls"]) for r in group)
            yield (name, "调用模型" if called else "未调用模型", len(group), calls,
                   times[ceil(.95*len(group))-1], tokens, f"{tokens/len(group):.1f}")


if __name__ == "__main__":
    path = Path(__file__).resolve().parents[1] / "docs/paired-flash.csv"
    with path.open(encoding="utf8", newline="") as source:
        for row in summarize(list(csv.DictReader(source))):
            print("|" + "|".join(map(str, row)) + "|")
