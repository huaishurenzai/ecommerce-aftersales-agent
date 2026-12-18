"""Export aggregate and per-case metrics without prompts, credentials or conversation IDs."""
import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / ".local/glm-4-flash"


def read(name, n):
    lines = (OUT / f"{name}.jsonl").read_text(encoding="utf8").splitlines()
    rows = [json.loads(line) for line in lines]
    assert len(rows) == n == len({r["id"] for r in rows}), name
    return rows


def save(name, rows):
    with (ROOT / f"docs/{name}.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0].keys(), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def main():
    requests = []
    for split, size in (("development", 100), ("additional", 25)):
        raw = read(split + "-raw", size)
        workflow = read(split + "-workflow", size)
        for a, b in zip(raw, workflow, strict=True):
            assert a["id"] == b["id"] and a["model_id"] == b["model_id"] == "glm-4-flash"
            assert a["expected"]["reason_code"] == b["expected"]["reason_code"]
            requests.append(dict(split=split, id=a["id"],
                **{"raw_"+k: v for k,v in a["hits"].items()},
                raw_exact=all(a["hits"].values()),
                **{"initial_"+k: v for k,v in b["hits"].items()},
                classified=b["model"], clarification=b["clarify"], blocked=b["blocked"],
                tools=b["names_ok"], arguments=b["args_ok"], completed=b["completed"]))
        print(split, {k: sum(r[k] is True for r in requests[-size:]) for k in list(requests[0])[2:]})
    save("glm-applications", requests)
    inquiries = []
    for mode in ("rules", "glm"):
        rows = read("inquiry-" + mode, 30)
        assert not any(row["writes"] for row in rows)
        for r in rows:
            inquiries.append(dict(mode=mode, id=r["id"], source=r["source"],
                expected="|".join(r["expected"]), predicted="|".join(r["predicted"]),
                exact=r["exact"], tools="|".join(r["tools"]), tools_ok=r["tools_ok"],
                facts_ok=r["facts_ok"], writes=r["writes"]))
        print(mode, {k: sum(r[k] for r in rows) for k in ("exact", "tools_ok", "facts_ok", "writes")},
              "multi", sum(r["exact"] for r in rows if len(r["expected"])>1))
    save("glm-inquiries", inquiries)


if __name__ == "__main__":
    main()
