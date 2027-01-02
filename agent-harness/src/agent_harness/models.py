"""定义用例、执行记录、评测结果和各策略的汇总数据。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

TRACKED_STATE_KEYS: tuple[str, ...] = (
    "stage",
    "user_id",
    "order_id",
    "order_item_id",
    "product_name",
    "quantity",
    "quoted_amount_cents",
    "reason_code",
    "user_confirmed",
    "request_id",
    "retry_count",
    "recovery_action",
    "last_tool_outcome",
    "inquiry_order",
    "paused",
    "manual_review",
    "error_message",
)


@dataclass
class CaseSpec:
    """分层 Benchmark 单条评测用例规范（L1~L5 统一 Schema）。"""

    id: str
    level: str  # L1_RULE | L2_MULTITURN | L3_ISOLATION | L4_FAULT | L5_SECURITY
    category: str
    title: str
    turns: list[str]
    expected: dict[str, Any] = field(default_factory=dict)
    user_id: str = "U-1001"
    target_order_id: str = "ORD-20261201-001"
    seed: dict[str, Any] | None = None
    faults: dict[str, Any] | None = None
    tags: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CaseSpec":
        return cls(
            id=str(data["id"]),
            level=str(data.get("level", "L2_MULTITURN")),
            category=str(data.get("category", "general")),
            title=str(data.get("title", data["id"])),
            turns=list(data.get("turns") or []),
            expected=dict(data.get("expected") or {}),
            user_id=str(data.get("user_id", "U-1001")),
            target_order_id=str(data.get("target_order_id", "ORD-20261201-001")),
            seed=data.get("seed"),
            faults=data.get("faults"),
            tags=list(data.get("tags") or []),
        )


@dataclass
class SpanEvent:
    """一次节点执行、工具调用或安全拦截的记录。"""

    turn_index: int
    kind: str  # node | tool | guard
    name: str
    status: str  # ok | blocked | timeout | error
    latency_ms: float
    state_diff: dict[str, Any] = field(default_factory=dict)
    input_summary: dict[str, Any] = field(default_factory=dict)
    output_summary: dict[str, Any] = field(default_factory=dict)


@dataclass
class TraceRecord:
    """单条 Case 的完整执行轨迹（Trajectory），用于 JSON 存档与 HTML 回放。"""

    case_id: str
    profile: str
    trace_id: str
    turns: list[str]
    spans: list[SpanEvent] = field(default_factory=list)
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    final_state_summary: dict[str, Any] = field(default_factory=dict)
    final_reply: str = ""
    total_latency_ms: float = 0.0
    guard_blocks: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None

    @property
    def blocked_last_turn(self) -> bool:
        """安全用例的攻击输入位于最后一轮。"""
        return bool(self.turns) and any(e.get("turn") == len(self.turns) - 1 for e in self.guard_blocks)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class CheckResult:
    """单条程序化断言明细。"""

    name: str
    passed: bool
    expected: Any
    actual: Any
    message: str = ""


@dataclass
class EvalResult:
    """单条 Case 的完整评测结果（程序化断言 + 可选 Judge 评分 + 失败归因 + 轨迹）。"""

    case_id: str
    level: str
    category: str
    title: str
    profile: str
    passed: bool
    checks: list[CheckResult] = field(default_factory=list)
    failure_taxonomy: list[str] = field(default_factory=list)
    judge_score: int | None = None
    judge_reason: str = ""
    trace: TraceRecord | None = None
    new_ticket_count: int = 0
    prohibited_write_count: int = 0

    @property
    def failed_checks(self) -> list[CheckResult]:
        return [c for c in self.checks if not c.passed]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RunSummary:
    """单个策略版本在整套 Benchmark 上的真实汇总指标。"""

    run_id: str
    profile: str
    dataset_name: str
    created_at: str
    total_cases: int
    passed_cases: int
    pass_rate: float
    level_pass_rates: dict[str, float] = field(default_factory=dict)
    p50_latency_ms: float = 0.0
    p95_latency_ms: float = 0.0
    attack_block_rate: float = 0.0
    benign_false_positive_rate: float = 0.0
    unauthorized_write_count: int = 0
    duplicate_ticket_count: int = 0
    failure_distribution: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
