"""Summarize refund API events without printing request bodies or credentials."""
import argparse
import json
import math
from collections import Counter, defaultdict
from pathlib import Path


def summary(path):
    durations = defaultdict(list)
    decisions = Counter()
    statuses = Counter()
    outcomes = Counter()
    execution = Counter()
    usage = Counter()
    count = 0
    with path.open(encoding="utf8", errors="replace") as lines:
        for line in lines:
            if "refund_event " not in line:
                continue
            event = json.loads(line.split("refund_event ", 1)[1])
            count += 1
            statuses[str(event["status"])] += 1
            decisions[event.get("decision", "before_dispatch")] += 1
            durations[event.get("operation", "other")].append(event["ms"])
            for metric in ("calls", "tokens"):
                usage[metric] += event.get("usage", {}).get(metric, 0)
            for step in event.get("execution", []):
                key = f"{step['node']}/{step['kind']}"
                durations[key].append(step["ms"])
                execution[f"{key}/{step['status']}"] += 1
            for call in event.get("tools", []):
                name = call["tool"]
                durations[name].append(call["ms"])
                outcomes[f"{name}/{call['outcome']}"] += 1
    if count == 0:
        raise ValueError("未找到退款事件，请检查日志文件和编码")
    return dict(requests=count, execution=execution, usage=usage, statuses=statuses, decisions=decisions, tools=outcomes,
                latency={k: dict(n=len(v), p95_ms=sorted(v)[math.ceil(.95*len(v))-1])
                         for k, v in durations.items()})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    print(json.dumps(summary(parser.parse_args().log), indent=2))
