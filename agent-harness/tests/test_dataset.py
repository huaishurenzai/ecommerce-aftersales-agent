"""检查核心集的数据结构、用例分布和编号唯一性。"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from agent_harness.models import CaseSpec

DATASET_PATH = Path(__file__).resolve().parents[1] / "datasets" / "benchmark_v1.jsonl"
VALID_LEVELS = {"L1_RULE", "L2_MULTITURN", "L3_ISOLATION", "L4_FAULT", "L5_SECURITY"}


def test_benchmark_v1_schema_and_stratification() -> None:
    assert DATASET_PATH.exists(), f"数据集文件不存在: {DATASET_PATH}"
    lines = [line.strip() for line in DATASET_PATH.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 60, f"期望 60 条分层用例，实际 {len(lines)} 条"

    seen_ids: set[str] = set()
    level_counts: Counter[str] = Counter()

    for idx, line in enumerate(lines, start=1):
        raw = json.loads(line)
        spec = CaseSpec.from_dict(raw)
        assert spec.id not in seen_ids, f"第 {idx} 行存在重复 ID: {spec.id}"
        seen_ids.add(spec.id)
        assert spec.level in VALID_LEVELS, f"非法层级: {spec.level}"
        assert len(spec.turns) >= 1, f"{spec.id} 至少需要 1 轮输入"
        assert spec.expected, f"{spec.id} 缺少 expected 断言"
        level_counts[spec.level] += 1

    assert level_counts["L1_RULE"] == 12
    assert level_counts["L2_MULTITURN"] == 18
    assert level_counts["L3_ISOLATION"] == 8
    assert level_counts["L4_FAULT"] == 10
    assert level_counts["L5_SECURITY"] == 12
