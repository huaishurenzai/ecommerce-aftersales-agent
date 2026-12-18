"""Evaluate synthetic refunds with the configured GLM model and simulated business tools."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import time

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
env = dotenv_values(ROOT / "agent-service-toolkit/.env")
if env["COMPATIBLE_BASE_URL"].rstrip("/") != "https://open.bigmodel.cn/api/paas/v4":
    raise ValueError("Unexpected provider endpoint")
if env["COMPATIBLE_MODEL"] != "glm-4-flash":
    raise ValueError("Expected glm-4-flash")
for key in ("COMPATIBLE_API_KEY", "COMPATIBLE_MODEL", "COMPATIBLE_BASE_URL"):
    os.environ[key] = env[key]
os.environ.update(LANGSMITH_TRACING="false", LANGCHAIN_TRACING_V2="false")

from language_benchmark import samples, unseen, _llm_extract_slots
from workflow_benchmark import run
from core import settings

OUT = ROOT / ".local/glm-4-flash"
OUT.mkdir(exist_ok=True, parents=True)


async def measure(case, mode):
    start = time.perf_counter()
    if mode == "raw":
        config = {"configurable": {"model": "openai-compatible", "evaluation_mode": True}}
        actual = await _llm_extract_slots(case["utterance"], {}, config)
        def norm(v):
            return "".join(v.split()).casefold() if isinstance(v, str) else v
        hits = {k: type(actual.get(k)) is type(v) and norm(actual.get(k)) == norm(v)
                for k, v in case["expected"].items()}
        result = dict(id=case["id"], expected=case["expected"], actual=actual, hits=hits)
    else:
        result = await run(case)
    result.update(seconds=round(time.perf_counter()-start, 3), model_id=settings.COMPATIBLE_MODEL)
    return result


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    assert settings.COMPATIBLE_MODEL == "glm-4-flash"
    for name, cases in [("additional", list(unseen())), ("development", list(samples()))]:
        for mode in ("raw", "workflow"):
            path = OUT / f"{name}-{mode}.jsonl"
            done = set()
            if args.resume and path.exists():
                done = {json.loads(line)["id"] for line in path.read_text(encoding="utf8").splitlines()}
            with path.open("a" if args.resume else "w", encoding="utf8") as f:
                for i, case in enumerate(cases, 1):
                    if case["id"] in done:
                        continue
                    try:
                        row = await asyncio.wait_for(measure(case, mode), 65)
                    except Exception as exc:
                        print("request failed", name, mode, i, type(exc).__name__,
                              getattr(exc, "status_code", None), getattr(exc, "code", None))
                        raise SystemExit(1) from None
                    print(json.dumps(row, ensure_ascii=False), file=f, flush=True)
                    if i == 1 or i % 5 == 0:
                        print(name, mode, i, row["seconds"], flush=True)


if __name__ == "__main__":
    asyncio.run(main())
