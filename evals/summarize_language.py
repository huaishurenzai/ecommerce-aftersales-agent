"""Rebuild the per-case results and print independent denominators."""
import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read(name, size):
    path = ROOT / ".local" / name
    rows = [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]
    if len(rows) != size or len({row["id"] for row in rows}) != size:
        raise ValueError(f"Expected {size} distinct rows in {path}")
    return rows


def main():
    raw = read("language-results.jsonl", 100)
    print("model", {k: sum(r["hits"][k] for r in raw) for k in raw[0]["hits"]},
          "exact", sum(all(r["hits"].values()) for r in raw))
    examples = {r["id"]: r for r in raw}
    output = []
    for split, filename, n in [("development", "workflow-results.jsonl", 100),
                               ("additional", "workflow-unseen.jsonl", 25)]:
        rows = read(filename, n)
        print(split, "initial", {k: sum(r["hits"][k] for r in rows) for k in rows[0]["hits"]})
        print({k: sum(bool(r[k]) for r in rows) for k in
               ("model", "clarify", "blocked", "names_ok", "args_ok", "completed")})
        print("without extra answer", sum(r["completed"] and not r["clarify"] for r in rows))
        for row in rows:
            prompt = examples.get(row["id"])
            if split == "development" and (not prompt or prompt["item"] != row["expected"]["order_item_id"]
                    or prompt["expected"]["reason_code"] != row["expected"]["reason_code"]):
                raise ValueError(row["id"])
            output.append(dict(split=split, id=row["id"], expected_reason=row["expected"]["reason_code"],
                               initial_reason=row["actual"]["reason_code"],
                               **{"raw_" + k: v for k, v in (prompt["hits"] if prompt else {}).items()},
                               **{"initial_" + k + "_ok": v for k, v in row["hits"].items()},
                               **{k: row[k] for k in ("model", "clarify", "blocked", "names_ok", "args_ok",
                                                    "status", "expected_status", "amount", "expected_amount",
                                                    "completed")}))
    with (ROOT / "docs/refund-evaluation.csv").open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(output[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(output)


if __name__ == "__main__":
    main()
