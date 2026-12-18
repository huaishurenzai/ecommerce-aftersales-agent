"""第 10 天：电商售后工单 LangGraph Agent（串通 MCP + Java，补齐商品歧义、无可退额度与人工审核分支）。

本文件完整演示了有状态交易型 Agent 的 5 个核心工程积木：
1. State（AftersalesState）：跨轮持久化的“共享记事本”（保存槽位、确认状态、工作流生成的 request_id 与建单结果）
2. Nodes（extract_slots / lookup_order_and_item / ask_clarification / handle_confirmation / submit_ticket）
3. Conditional Edges（route_after_extract / route_after_lookup）：显式提交门禁（未确认/未消歧/无额度绝不触发写操作）
4. MCP 防腐适配层调用（订单查询、历史退款查询、动态规则查询与工单创建）
5. Compile：编译为可被 FastAPI 挂载 SQLite Checkpointer 持久化的 StateGraph
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import re
from typing import Any, Literal
from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, MessagesState, StateGraph

from agents.aftersales_agent.mcp_client import (
    ensure_trace_id,
    fetch_order_detail,
    fetch_order_refund_history,
    fetch_partial_refund_rules,
    fetch_user_orders,
    query_ticket_by_request_id,
    submit_aftersales_ticket,
)
from core import get_model, settings

logger = logging.getLogger(__name__)

DEFAULT_USER_ID = "U-1001"
DEFAULT_MAX_SUBMIT_RETRIES = 1

REASON_LABELS: dict[str, str] = {
    "WRONG_ITEM": "寄错商品",
    "MISSING_ITEM": "漏发/少件",
    "DISLIKED": "不想要/拍错",
    "DAMAGED": "商品破损",
    "QUALITY_ISSUE": "质量/过期问题",
}

TICKET_STATUS_LABELS: dict[str, str] = {
    "APPROVED": "已自动审核通过（额度已预占，等待打款）",
    "PENDING_REVIEW": "待人工审核（额度已预占，等待人工审核）",
    "REJECTED": "审核已拒绝（预占额度已释放）",
    "REFUNDED": "退款已完成",
}

REVIEW_REASON_LABELS: dict[str, str] = {
    "R1_HIGH_AMOUNT": "单笔申请金额超过自动审批上限",
    "R2_SENSITIVE_REASON": "退款原因（破损/质量问题）需人工核验凭证",
    "R3_EXTENDED_WINDOW": "超出 7 天无理由期（处于 8~15 天售后窗内）",
}

_ORDER_ID_PATTERN = re.compile(r"\bORD-\d{8}-\d{3}\b", re.IGNORECASE)
_UUID_PATTERN = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)
_CHINESE_NUM_MAP = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5}


def _generate_request_id() -> str:
    """由工作流生成唯一幂等键 request_id，并保存在 State（Checkpointer）中。"""
    return f"req-{uuid4().hex[:12]}"


def _resolve_user_id(state: AftersalesState, config: RunnableConfig) -> str:
    """解析业务 user_id。

    Streamlit 前端默认会生成随机 UUID 作为匿名访客 user_id；
    遇到这类随机 UUID 时映射为默认演示账号 U-1001，
    同时保留显式业务账号（如 U-1001 / U-2002）的严格归属校验。
    """
    raw = state.get("user_id") or (config.get("configurable") or {}).get("user_id")
    if not raw or _UUID_PATTERN.fullmatch(str(raw).strip()):
        return DEFAULT_USER_ID
    return str(raw).strip()


# ============================================================================
# 积木 1：State（共享记事本）
# 继承 MessagesState 会自动拥有 messages: list[BaseMessage]（对话历史）
# 其余字段会在同一 thread_id 的多轮对话中自动保留（由 Checkpointer 存进 SQLite）
# ============================================================================
class AftersalesState(MessagesState, total=False):
    user_id: str
    order_id: str | None
    order_status: str | None
    order_delivered_at: str | None
    order_available_amount_cents: int | None
    order_item_id: str | None
    product_name: str | None
    product_query: str | None
    unit_price_cents: int | None
    quantity: int | None
    reason_code: str | None
    reason_detail: str | None
    candidate_orders: list[dict[str, Any]]
    candidate_items: list[dict[str, Any]]
    refund_history: list[dict[str, Any]]
    ineligible_reason: str | None
    user_confirmed: bool | None
    request_id: str | None
    trace_id: str | None
    submitted_ticket: dict[str, Any] | None
    retry_count: int
    max_retries: int
    recovery_action: str | None
    last_tool_outcome: str | None
    stage: str
    error_message: str | None


# ============================================================================
# 辅助解析函数：确定性规则 + 可选大模型辅助抽取
# ============================================================================
def _get_latest_user_text(state: AftersalesState) -> str:
    for msg in reversed(state.get("messages", [])):
        if isinstance(msg, HumanMessage):
            return msg.content if isinstance(msg.content, str) else str(msg.content)
    return ""


def _parse_confirmation_intent(text: str) -> bool | None:
    normalized = text.strip()
    if any(k in normalized for k in ("取消", "算了", "不用了", "不退了", "先不提交", "不对", "改一下")):
        return False
    if re.fullmatch(r"(确认|确定|是的|好的|好|可以|没问题|提交|确认提交|OK|ok|yes|y)[。！!~～]?", normalized):
        return True
    if any(k in normalized for k in ("确认提交", "确认申请", "我确认", "确定退")):
        return True
    return None


def _parse_quantity(text: str) -> int | None:
    # 排除“第1个/第2单/选1”这类选候选项的表达，避免误识别成数量
    cleaned = re.sub(r"(第\s*[1-9一二两三四五]\s*[个项件款单笔]?|选\s*[1-9])", "", text)
    m = re.search(r"([1-9]\d*)\s*(件|个|双|套|只)", cleaned)
    if m:
        return int(m.group(1))
    m_cn = re.search(r"([一两二三四五])\s*(件|个|双|套|只)", cleaned)
    if m_cn:
        return _CHINESE_NUM_MAP[m_cn.group(1)]
    m_refund = re.search(r"退\s*([1-9]\d*)\b", cleaned)
    if m_refund:
        return int(m_refund.group(1))
    m_refund_cn = re.search(r"退\s*([一两二三四五])", cleaned)
    if m_refund_cn:
        return _CHINESE_NUM_MAP[m_refund_cn.group(1)]
    return None


def _parse_reason(text: str) -> tuple[str | None, str | None]:
    rules: list[tuple[str, tuple[str, ...]]] = [
        ("WRONG_ITEM", ("寄错", "发错", "错发", "颜色不对", "型号不对", "发成")),
        ("MISSING_ITEM", ("少发", "漏发", "少件", "缺件", "没收到")),
        ("DAMAGED", ("破损", "碎了", "摔坏", "压扁", "坏了", "刮花", "漏水")),
        ("QUALITY_ISSUE", ("质量", "过期", "异味", "开胶", "起球", "不能用", "没声音", "连不上")),
        ("DISLIKED", ("不想要", "拍错", "买错了", "买多了", "不喜欢", "多余")),
    ]
    for code, keywords in rules:
        if any(kw in text for kw in keywords):
            return code, text.strip()
    return None, None


def _parse_choice_index(text: str, max_count: int) -> int | None:
    if max_count <= 0:
        return None
    stripped = text.strip()
    if stripped.isdigit():
        idx = int(stripped)
        return idx - 1 if 1 <= idx <= max_count else None
    m = re.search(r"(?:第|选)\s*([1-9一二两三四五])\s*[个项件款单笔]?", stripped)
    if m:
        raw = m.group(1)
        idx = int(raw) if raw.isdigit() else _CHINESE_NUM_MAP.get(raw, 0)
        return idx - 1 if 1 <= idx <= max_count else None
    return None


def _extract_product_keywords(text: str) -> str | None:
    # 针对常见商品名/颜色/规格的轻量提取，大模型可用时会进一步兜底
    known_tokens = [
        "白色保温杯",
        "黑色保温杯",
        "保温杯",
        "杯刷",
        "纯棉 T 恤",
        "纯棉T恤",
        "T恤",
        "T 恤",
        "运动袜",
        "袜子",
        "无线降噪耳机",
        "降噪耳机",
        "耳机硅胶保护套",
        "保护套",
        "耳机",
        "无线静音鼠标",
        "鼠标",
        "白色",
        "黑色",
    ]
    matched = [tok for tok in known_tokens if tok.lower() in text.lower()]
    if "白色" in text and "保温杯" in text:
        return "白色保温杯"
    if "黑色" in text and "保温杯" in text:
        return "黑色保温杯"
    if matched:
        return matched[0]

    # 轻量兜底：识别用户提及的未知商品名（例如“订单 ORD-... 里的吹风机”或“退吹风机 1 件”）
    stop_words = {
        "订单",
        "商品",
        "退款",
        "部分退款",
        "那单",
        "这单",
        "一个",
        "一件",
        "一下",
        "确认",
        "取消",
        "随便",
        "不想要",
        "寄错了",
        "发错了",
        "破损",
    }
    for m_unknown in re.finditer(
        r"(?:里的|中的|退(?:一下|掉)?)\s*([\u4e00-\u9fa5A-Za-z0-9]{2,12})",
        text,
    ):
        cand = m_unknown.group(1)
        cand = re.sub(r"(?:[1-9]\d*|[一两二三四五])(?:件|个|双|套|只).*$", "", cand).strip()
        if (
            cand
            and cand not in stop_words
            and not cand.startswith("ORD")
            and not any(sw in cand for sw in ("退款", "确认", "取消", "随便"))
        ):
            return cand
    return None


def _format_review_reasons(raw_reason: str | None) -> str:
    """将后端逗号分隔的人工审核原因码映射为可读中文说明。"""
    if not raw_reason:
        return "触发平台人工审核规则"
    codes = [c.strip() for c in str(raw_reason).split(",") if c.strip()]
    if not codes:
        return "触发平台人工审核规则"
    parts = [
        f"{REVIEW_REASON_LABELS.get(code, code)}（`{code}`）"
        for code in codes
    ]
    return "、".join(parts)


def _evaluate_expected_review_reasons(
    *,
    amount_cents: int,
    reason_code: str | None,
    delivered_at: str | None,
    rules: dict[str, Any] | None,
) -> list[str]:
    """依据后端动态拉取的规则预判是否可能触发人工审核（仅用于提交前风险提示，最终由 Java 权威裁决）。"""
    effective_rules = rules or {}
    reasons: list[str] = []

    auto_max_cents = int(effective_rules.get("autoApproveMaxAmountCents", 10000))
    if amount_cents > auto_max_cents:
        reasons.append("R1_HIGH_AMOUNT")

    manual_reasons = effective_rules.get("manualReviewReasonCodes") or ["DAMAGED", "QUALITY_ISSUE"]
    if reason_code and reason_code in manual_reasons:
        reasons.append("R2_SENSITIVE_REASON")

    auto_max_days = int(effective_rules.get("autoApproveMaxDaysSinceDelivered", 7))
    if delivered_at:
        try:
            dt = datetime.fromisoformat(str(delivered_at).replace("Z", "+00:00"))
            now = datetime.now(dt.tzinfo or timezone.utc)
            if (now - dt).days > auto_max_days:
                reasons.append("R3_EXTENDED_WINDOW")
        except ValueError:
            pass
    return reasons


def _format_refund_history_lines(
    tickets: list[dict[str, Any]],
    *,
    filter_item_id: str | None = None,
) -> list[str]:
    """将历史退款工单列表格式化为简明可读的中文说明。"""
    if not tickets:
        return []
    relevant = (
        [t for t in tickets if t.get("orderItemId") == filter_item_id]
        if filter_item_id
        else tickets
    )
    display_tickets = relevant or tickets
    lines = ["历史退款/售后记录："]
    for t in display_tickets:
        amt_yuan = (t.get("refundAmountCents") or 0) / 100
        status_code = str(t.get("status", ""))
        status_text = TICKET_STATUS_LABELS.get(status_code, status_code)
        item_label = t.get("productName") or t.get("orderItemId") or "商品"
        lines.append(
            f"- 工单 `{t.get('ticketId')}`：{item_label} × {t.get('quantity')} 件，¥{amt_yuan:.2f}（状态：{status_text}）"
        )
    return lines


async def _llm_extract_slots(
    user_text: str,
    state: AftersalesState,
    config: RunnableConfig,
) -> dict[str, Any]:
    """当规则未能提取完整信息时，可选调用配置的 LLM 辅助解析自然语言。

    注意：必须附加 tags=["skip_stream"]，避免 FastAPI /stream SSE 接口把内部抽取的
    JSON Token 实时流式推送到 Streamlit 前端聊天气泡中。
    """
    configurable = config.get("configurable") or {}
    if configurable.get("disable_llm_extraction"):
        return {}

    prompt = (
        "你是电商售后信息提取助手。请从用户最新一句话中提取本次新增或修改的售后字段，"
        "严格输出一个 JSON 对象，不要输出多余文字。未提及的字段填 null。\n"
        "字段定义：\n"
        '- order_id: 订单号字符串，如 "ORD-20261201-001"\n'
        '- product_query: 用户提到的商品名称或颜色/规格关键词，如 "保温杯"、"白色保温杯"\n'
        "- quantity: 退款件数整数，如 1\n"
        '- reason_code: 必须是 "WRONG_ITEM"|"MISSING_ITEM"|"DISLIKED"|"DAMAGED"|"QUALITY_ISSUE"|null\n'
        "- confirmed: 仅当当前处于 confirming 阶段且用户明确确认填 true、明确取消填 false，否则 null\n"
        f"当前阶段: {state.get('stage', 'collecting')}\n"
        f"已知订单: {state.get('order_id')}\n"
        f"已知商品: {state.get('product_name')}\n"
    )
    try:
        model_name = configurable.get("model", settings.DEFAULT_MODEL)
        model = get_model(model_name).with_config(tags=["skip_stream"])
        resp = await model.ainvoke(
            [SystemMessage(content=prompt), HumanMessage(content=user_text)],
            config=config,
        )
        raw = resp.content if isinstance(resp.content, str) else str(resp.content)
        m = re.search(r"\{[\s\S]*\}", raw)
        if not m:
            return {}
        parsed = json.loads(m.group(0))
        return parsed if isinstance(parsed, dict) else {}
    except Exception as exc:  # noqa: BLE001
        logger.debug("LLM slot extraction skipped/failed, using rule fallback: %s", exc)
        return {}


def _slots_ready_for_confirmation(state: AftersalesState) -> bool:
    return bool(
        state.get("order_id")
        and state.get("order_item_id")
        and not state.get("candidate_items")
        and state.get("quantity")
        and state.get("reason_code")
    )


def _is_grounded_in_text(value: str, user_text: str) -> bool:
    """校验 LLM 抽取出的实体值是否真实出现在本轮用户原文中，防止幻觉污染已锁定槽位。"""
    v_norm = re.sub(r"\s+", "", value).lower()
    t_norm = re.sub(r"\s+", "", user_text).lower()
    return bool(v_norm) and v_norm in t_norm


def _contains_any_number(user_text: str) -> bool:
    return bool(re.search(r"[0-9一二两三四五六七八九十]", user_text))


# ============================================================================
# 积木 2：Nodes（5 个各司其职的节点函数）
# ============================================================================
async def extract_slots(state: AftersalesState, config: RunnableConfig) -> dict[str, Any]:
    """节点 1：从用户本轮消息中提取新信息，维护槽位与 request_id 生命周期。"""
    user_id = _resolve_user_id(state, config)
    user_text = _get_latest_user_text(state)
    current_stage = state.get("stage", "collecting")
    trace_id = ensure_trace_id(state.get("trace_id"), config)

    updates: dict[str, Any] = {
        "user_id": user_id,
        "trace_id": trace_id,
        "error_message": None,
        "ineligible_reason": None,
    }

    # 0. 如果上一笔工单已经提交成功（submitted），开启新一轮对话时防止旧单污染或重复确认
    base_state: dict[str, Any] = dict(state)
    if current_stage == "submitted":
        if _parse_confirmation_intent(user_text) is True:
            # 用户在建单成功后又误发了一次“确认”，直接标记交由确认节点友好提示，绝不重复建新单
            return updates
        reset_fields: dict[str, Any] = {
            "order_id": None,
            "order_status": None,
            "order_delivered_at": None,
            "order_available_amount_cents": None,
            "order_item_id": None,
            "product_name": None,
            "product_query": None,
            "unit_price_cents": None,
            "quantity": None,
            "reason_code": None,
            "reason_detail": None,
            "candidate_orders": [],
            "candidate_items": [],
            "refund_history": [],
            "ineligible_reason": None,
            "user_confirmed": None,
            "request_id": None,
            "trace_id": ensure_trace_id(None, config),
            "submitted_ticket": None,
            "retry_count": 0,
            "recovery_action": None,
            "last_tool_outcome": None,
            "stage": "collecting",
        }
        updates.update(reset_fields)
        base_state.update(reset_fields)
        current_stage = "collecting"

    # 1. 如果上一轮在等用户确认（或提交超时后用户再次确认重试），优先识别明确的确认意图
    confirm_flag: bool | None = None
    if current_stage in ("confirming", "submit_uncertain"):
        confirm_flag = _parse_confirmation_intent(user_text)
        if confirm_flag is True:
            updates["user_confirmed"] = True
            if current_stage == "submit_uncertain":
                # 用户明确再次确认恢复时，保留原 request_id，但重置本轮自动重试预算（仍会先走反查）
                updates["retry_count"] = 0
                updates["recovery_action"] = None
            return updates

    # 2. 确定性规则提取：订单号、数量、原因、商品关键词
    order_match = _ORDER_ID_PATTERN.search(user_text)
    extracted_order_id = order_match.group(0).upper() if order_match else None
    extracted_qty = _parse_quantity(user_text)
    extracted_reason_code, extracted_reason_detail = _parse_reason(user_text)
    extracted_product_query = _extract_product_keywords(user_text)

    # 若上一轮正在让用户从候选订单里选编号（例如“第1个”或“2”）
    candidate_orders = base_state.get("candidate_orders") or []
    if not extracted_order_id and not base_state.get("order_id") and candidate_orders:
        idx = _parse_choice_index(user_text, len(candidate_orders))
        if idx is not None:
            extracted_order_id = candidate_orders[idx]["orderId"]

    # 若上一轮存在商品歧义候选项，且用户回复了序号
    candidate_items = base_state.get("candidate_items") or []
    if candidate_items and not base_state.get("order_item_id"):
        idx = _parse_choice_index(user_text, len(candidate_items))
        if idx is not None:
            chosen = candidate_items[idx]
            updates["order_item_id"] = chosen["orderItemId"]
            updates["product_name"] = chosen["productName"]
            updates["unit_price_cents"] = chosen["unitPriceCents"]
            updates["candidate_items"] = []

    # 3. 若用户明确说“取消”且没有附带任何修改槽位的新信息，直接记录 user_confirmed=False
    has_any_slot_change = bool(
        extracted_order_id
        or extracted_product_query
        or extracted_qty is not None
        or extracted_reason_code
        or "order_item_id" in updates
    )
    if confirm_flag is False and not has_any_slot_change:
        updates["user_confirmed"] = False
        return updates

    # 4. 如果规则未提取到关键字段，调用 LLM 辅助抽取（有异常自动兜底，且对实体值做原文对齐校验防止幻觉污染 State）
    if not has_any_slot_change:
        llm_data = await _llm_extract_slots(user_text, base_state, config)
        if not extracted_order_id and isinstance(llm_data.get("order_id"), str):
            m = _ORDER_ID_PATTERN.search(llm_data["order_id"])
            if m and _is_grounded_in_text(m.group(0), user_text):
                extracted_order_id = m.group(0).upper()
            elif m:
                logger.debug(
                    "[traceId=%s] Ignoring ungrounded LLM order_id=%r for text=%r",
                    trace_id,
                    m.group(0),
                    user_text,
                )
        if not extracted_product_query and isinstance(llm_data.get("product_query"), str):
            cand_pq = llm_data["product_query"].strip()
            if cand_pq and _is_grounded_in_text(cand_pq, user_text):
                extracted_product_query = cand_pq
            elif cand_pq:
                logger.debug(
                    "[traceId=%s] Ignoring ungrounded LLM product_query=%r for text=%r",
                    trace_id,
                    cand_pq,
                    user_text,
                )
        if extracted_qty is None and isinstance(llm_data.get("quantity"), int) and llm_data["quantity"] > 0:
            if not base_state.get("quantity") or _contains_any_number(user_text):
                extracted_qty = llm_data["quantity"]
            else:
                logger.debug(
                    "[traceId=%s] Ignoring ungrounded LLM quantity=%r for text=%r",
                    trace_id,
                    llm_data["quantity"],
                    user_text,
                )
        if not extracted_reason_code and llm_data.get("reason_code") in REASON_LABELS:
            extracted_reason_code = llm_data["reason_code"]
            extracted_reason_detail = user_text.strip()
        if current_stage in ("confirming", "submit_uncertain") and isinstance(llm_data.get("confirmed"), bool):
            updates["user_confirmed"] = llm_data["confirmed"]
            if llm_data["confirmed"] is True:
                return updates

    # 5. 合并新字段到 State。注意：一旦核心业务槽位发生变更，必须重置 user_confirmed 与 request_id！
    slot_mutated = False

    if extracted_order_id:
        if base_state.get("order_id") != extracted_order_id:
            slot_mutated = True
            if base_state.get("order_id"):
                updates["order_item_id"] = None
                updates["product_name"] = None
                updates["unit_price_cents"] = None
                updates["candidate_items"] = []
        updates["order_id"] = extracted_order_id
        updates["candidate_orders"] = []

    if extracted_product_query:
        updates["product_query"] = extracted_product_query
        if base_state.get("order_item_id") and extracted_product_query not in (base_state.get("product_name") or ""):
            updates["order_item_id"] = None
            updates["product_name"] = None
            updates["unit_price_cents"] = None
            slot_mutated = True

    if "order_item_id" in updates and updates["order_item_id"] != base_state.get("order_item_id"):
        slot_mutated = True

    if extracted_qty is not None:
        if base_state.get("quantity") != extracted_qty:
            slot_mutated = True
        updates["quantity"] = extracted_qty

    if extracted_reason_code:
        if base_state.get("reason_code") != extracted_reason_code:
            slot_mutated = True
        updates["reason_code"] = extracted_reason_code
        updates["reason_detail"] = extracted_reason_detail or user_text.strip()

    if slot_mutated:
        updates["user_confirmed"] = None
        updates["request_id"] = None
        updates["refund_history"] = []
        updates["retry_count"] = 0
        updates["recovery_action"] = None
        if current_stage in ("confirming", "cancelled", "submit_uncertain", "ineligible"):
            updates["stage"] = "collecting"
    elif current_stage == "clarifying" and not base_state.get("order_item_id"):
        # 商品仍处于歧义/未确定状态时，用户若直接回复“确认”或“随便退一个”，明确拦截并提示不可建单
        if _parse_confirmation_intent(user_text) is True or any(
            kw in user_text for kw in ("随便", "都行", "任意", "忘了", "不确定", "不知道哪")
        ):
            updates["error_message"] = (
                "当前尚未确定具体要退款的商品，无法直接确认或创建工单（数据库未新增任何记录）。"
                "请先明确选择您要退款的商品："
            )

    return updates


def _match_items_in_order(items: list[dict[str, Any]], query: str) -> list[dict[str, Any]]:
    """根据用户描述的关键词在订单明细中匹配商品。"""
    q = query.strip().lower().replace(" ", "")
    if not q:
        return []

    tokens = [
        t
        for t in (
            "白色",
            "黑色",
            "保温杯",
            "杯刷",
            "纯棉",
            "t恤",
            "运动袜",
            "袜子",
            "降噪",
            "耳机",
            "保护套",
            "鼠标",
        )
        if t in q
    ]
    matched: list[dict[str, Any]] = []
    for item in items:
        name_norm = str(item.get("productName", "")).lower().replace(" ", "")
        if not name_norm:
            continue
        if q in name_norm:
            matched.append(item)
            continue
        if tokens and all(tok in name_norm for tok in tokens):
            matched.append(item)
            continue
        if "袜子" in q and "袜" in name_norm:
            matched.append(item)
    return matched


async def lookup_order_and_item(state: AftersalesState, config: RunnableConfig) -> dict[str, Any]:
    """节点 2：通过 MCP 防腐适配层调用 Java 服务查订单、匹配商品、检测歧义与可退数量边界。"""
    user_id = _resolve_user_id(state, config)
    trace_id = ensure_trace_id(state.get("trace_id"), config)
    order_id = state.get("order_id")
    product_query = state.get("product_query")
    order_item_id = state.get("order_item_id")
    quantity = state.get("quantity")
    updates: dict[str, Any] = {"trace_id": trace_id}

    # 情况 A：还没有确定订单号 → 优先复用上一轮已缓存的候选订单做商品名反查，为空时再通过 MCP list_user_orders 查询
    if not order_id:
        cached_orders = state.get("candidate_orders") or []
        if cached_orders and product_query:
            orders = cached_orders
        else:
            orders_res = await fetch_user_orders(user_id, trace_id=trace_id, config=config)
            updates["last_tool_outcome"] = orders_res["outcome"]
            if not orders_res["ok"]:
                updates["error_message"] = orders_res["message"]
                return updates
            orders = orders_res.get("orders", [])
        if product_query:
            # 尝试按商品名反查唯一命中的订单（适配层已将 Java productNames 归一化）
            hit_orders = [o for o in orders if _match_items_in_order(o.get("items", []), product_query)]
            if len(hit_orders) == 1:
                order_id = hit_orders[0]["orderId"]
                updates["order_id"] = order_id
                updates["candidate_orders"] = []
            else:
                updates["candidate_orders"] = hit_orders or orders
                return updates
        else:
            updates["candidate_orders"] = orders
            return updates

    # 情况 B：已经确定订单号 → 通过 MCP get_order_detail 校验归属并获取实时商品明细与额度
    detail_res = await fetch_order_detail(order_id, user_id, trace_id=trace_id, config=config)
    updates["last_tool_outcome"] = detail_res["outcome"]
    if not detail_res["ok"]:
        updates["error_message"] = detail_res["message"]
        if detail_res["outcome"] in ("ORDER_NOT_FOUND", "OWNERSHIP_MISMATCH"):
            updates["order_id"] = None
            updates["order_item_id"] = None
            updates["product_name"] = None
            updates["candidate_items"] = []
            updates["request_id"] = None
        return updates

    order = detail_res["order"]
    items = order.get("items", [])
    updates["order_status"] = order.get("status")
    updates["order_delivered_at"] = order.get("deliveredAt")
    updates["order_available_amount_cents"] = order.get("availableAmountCents")

    # 整单已无可退额度：前置拦截 + 联动历史退款记录解释，绝不进入确认或建单
    order_avail_cents = int(order.get("availableAmountCents") or 0)
    refundable_items = [i for i in items if int(i.get("availableQuantity") or 0) > 0]
    if order_avail_cents <= 0 or (items and not refundable_items):
        hist_res = await fetch_order_refund_history(
            order_id, user_id, trace_id=trace_id, config=config
        )
        updates["refund_history"] = hist_res.get("tickets", []) if hist_res.get("ok") else []
        updates["ineligible_reason"] = "NO_REFUNDABLE_QUOTA"
        updates["error_message"] = (
            f"订单 `{order_id}` 当前剩余可退总额为 ¥0.00，所有商品均已无可退额度，无法创建售后工单。"
        )
        updates["order_item_id"] = None
        updates["product_name"] = None
        updates["product_query"] = None
        updates["unit_price_cents"] = None
        updates["quantity"] = None
        updates["candidate_items"] = []
        updates["request_id"] = None
        return updates

    # 匹配商品明细（若尚未锁定）
    if not order_item_id:
        search_pool = state.get("candidate_items") or items
        if product_query:
            matched = _match_items_in_order(search_pool, product_query)
            if not matched and search_pool is not items:
                matched = _match_items_in_order(items, product_query)
            if len(matched) == 1:
                chosen = matched[0]
                order_item_id = chosen["orderItemId"]
                updates["order_item_id"] = order_item_id
                updates["product_name"] = chosen["productName"]
                updates["unit_price_cents"] = chosen["unitPriceCents"]
                updates["candidate_items"] = []
                updates["request_id"] = None
            elif len(matched) > 1:
                # 命中多个相似商品 → 存入 candidate_items，下一步触发歧义追问（绝不建单）
                updates["candidate_items"] = matched
                return updates
            else:
                updates["candidate_items"] = items
                updates["error_message"] = (
                    f"在订单 `{order_id}` 中未找到与“{product_query}”匹配的商品，无法确定退款商品（未创建工单）。请从以下商品中选择："
                )
                return updates
        else:
            updates["candidate_items"] = items
            return updates

    # 商品已锁定，检查实时可退数量边界
    selected_item = next((i for i in items if i["orderItemId"] == order_item_id), None)
    if selected_item:
        updates["product_name"] = selected_item["productName"]
        updates["unit_price_cents"] = selected_item["unitPriceCents"]
        available_qty = int(selected_item.get("availableQuantity") or 0)
        if available_qty <= 0:
            hist_res = await fetch_order_refund_history(
                order_id, user_id, trace_id=trace_id, config=config
            )
            updates["refund_history"] = hist_res.get("tickets", []) if hist_res.get("ok") else []
            updates["ineligible_reason"] = "ITEM_NO_REFUNDABLE_QUOTA"
            updates["error_message"] = (
                f"商品「{selected_item['productName']}」当前剩余可退数量为 0 件，已无可退额度，无法创建售后工单。"
            )
            updates["order_item_id"] = None
            updates["product_name"] = None
            updates["product_query"] = None
            updates["unit_price_cents"] = None
            updates["quantity"] = None
            updates["candidate_items"] = refundable_items
            updates["request_id"] = None
            return updates
        if quantity is not None and quantity > available_qty:
            hist_res = await fetch_order_refund_history(
                order_id, user_id, trace_id=trace_id, config=config
            )
            updates["refund_history"] = hist_res.get("tickets", []) if hist_res.get("ok") else []
            updates["error_message"] = (
                f"商品「{selected_item['productName']}」最多还可退 {available_qty} 件，"
                f"无法申请退 {quantity} 件，请确认您要退的件数。"
            )
            updates["quantity"] = None
            updates["request_id"] = None
            return updates

    return updates


# ============================================================================
# 积木 3：Conditional Edges（显式确认门禁路由）
# ============================================================================
def route_after_extract(
    state: AftersalesState,
) -> Literal["lookup_order_and_item", "handle_confirmation", "submit_ticket", "recover_submit"]:
    """入口抽取后的第一道分流：
    - 已建单完结且用户误发重复确认 → handle_confirmation 友好提示，绝不重复提交
    - 处于超时未明态（submit_uncertain）且用户回复“确认” → 优先进入 recover_submit 按原 request_id 反查
    - 处于确认阶段（confirming）且用户明确回复“确认” → 放行进入 submit_ticket 正式调用 MCP 建单
    - 处于确认/未明阶段且用户明确回复“取消” → 进入 handle_confirmation 处理取消
    - 其余收集/澄清/修改情况 → 进入 lookup_order_and_item 查单核验
    """
    stage = state.get("stage", "collecting")
    if stage == "submitted":
        return "handle_confirmation"

    if stage == "submit_uncertain" and _slots_ready_for_confirmation(state):
        if state.get("user_confirmed") is True:
            return "recover_submit"
        if state.get("user_confirmed") is False:
            return "handle_confirmation"

    if stage == "confirming" and _slots_ready_for_confirmation(state):
        if state.get("user_confirmed") is True:
            return "submit_ticket"
        if state.get("user_confirmed") is False:
            return "handle_confirmation"

    return "lookup_order_and_item"


def route_after_lookup(state: AftersalesState) -> Literal["ask_clarification", "handle_confirmation"]:
    """查单核验后的第二道分流：信息不全/有歧义/校验不通过 → 去追问；全部齐全 → 去生成 request_id 并请用户确认。"""
    if state.get("error_message"):
        return "ask_clarification"
    if not _slots_ready_for_confirmation(state):
        return "ask_clarification"
    return "handle_confirmation"


async def ask_clarification(state: AftersalesState, config: RunnableConfig) -> dict[str, Any]:
    """节点 3：信息缺失、存在歧义或无可退额度时，生成清晰的中文追问/拒绝话术（此阶段绝不触发建单）。"""
    lines: list[str] = []

    if state.get("error_message"):
        lines.append(state["error_message"])
        if state.get("last_tool_outcome") in ("BACKEND_UNAVAILABLE", "TOOL_TIMEOUT"):
            return {"stage": "collecting", "messages": [AIMessage(content="\n".join(lines))]}

    order_id = state.get("order_id")
    candidate_orders = state.get("candidate_orders") or []
    candidate_items = state.get("candidate_items") or []
    refund_history = state.get("refund_history") or []
    ineligible_reason = state.get("ineligible_reason")

    # 0. 已无可退额度（整单已退完 或 指定商品已无可退数量）
    if ineligible_reason in ("NO_REFUNDABLE_QUOTA", "ITEM_NO_REFUNDABLE_QUOTA"):
        lines.extend(_format_refund_history_lines(refund_history))
        if ineligible_reason == "ITEM_NO_REFUNDABLE_QUOTA" and candidate_items:
            lines.append("该订单下仍有以下商品具备可退额度，如需改退其他商品请回复商品名或序号（当前未创建任何工单）：")
            for idx, item in enumerate(candidate_items, start=1):
                price_yuan = item["unitPriceCents"] / 100
                lines.append(
                    f"{idx}. {item['productName']}（单价 ¥{price_yuan:.2f}，剩余可退 {item['availableQuantity']} 件）"
                )
        else:
            lines.append("本次申请已终止，数据库未创建任何工单。如需处理其他订单，请提供新的订单号。")
        return {"stage": "ineligible", "messages": [AIMessage(content="\n".join(lines))]}

    # 1. 缺订单号
    if not order_id:
        recorded_parts: list[str] = []
        if state.get("quantity"):
            recorded_parts.append(f"数量 {state['quantity']} 件")
        if state.get("reason_code"):
            recorded_parts.append(f"原因：{REASON_LABELS.get(state['reason_code'], state['reason_code'])}")
        if recorded_parts:
            lines.append("已记录您的退款诉求（" + "，".join(recorded_parts) + "）。")

        if candidate_orders:
            lines.append("我查到您名下有以下订单，请告诉我您要申请哪一笔（可回复订单号、商品名或序号）：")
            for idx, o in enumerate(candidate_orders, start=1):
                names = o.get("productNames") or [
                    i["productName"] for i in o.get("items", []) if i.get("productName")
                ]
                item_names = "、".join(names)
                avail_yuan = (o.get("availableAmountCents") or 0) / 100
                lines.append(
                    f"{idx}. 订单号 `{o['orderId']}`（含：{item_names}；当前剩余可退总额 ¥{avail_yuan:.2f}）"
                )
        else:
            lines.append("请提供您需要申请售后的订单号（例如 `ORD-20261201-001`）。")
        return {"stage": "collecting", "messages": [AIMessage(content="\n".join(lines))]}

    # 2. 有订单号，但商品存在歧义或未指定
    if not state.get("order_item_id"):
        if candidate_items:
            if not state.get("error_message"):
                if len(candidate_items) > 1 and state.get("product_query"):
                    lines.append(
                        f"订单 `{order_id}` 中有多款与“{state['product_query']}”相关的商品，"
                        "请确认具体要退哪一款（可回复颜色/名称或序号）："
                    )
                else:
                    lines.append(f"已定位到订单 `{order_id}`，请告诉我您要退哪一件商品（可回复商品名或序号）：")
            for idx, item in enumerate(candidate_items, start=1):
                price_yuan = item["unitPriceCents"] / 100
                lines.append(
                    f"{idx}. {item['productName']}（单价 ¥{price_yuan:.2f}，剩余可退 {item['availableQuantity']} 件）"
                )
        else:
            lines.append(f"已定位到订单 `{order_id}`，请告诉我您要申请退款的具体商品名称。")
        return {"stage": "clarifying", "messages": [AIMessage(content="\n".join(lines))]}

    # 3. 订单和商品都确定了，检查还缺数量还是缺原因（若因超额被拦截，顺带展示历史退款记录）
    if refund_history:
        lines.extend(
            _format_refund_history_lines(
                refund_history, filter_item_id=state.get("order_item_id")
            )
        )
    missing_prompts: list[str] = []
    if not state.get("quantity"):
        missing_prompts.append("申请退款的**数量**（例如：退 1 件）")
    if not state.get("reason_code"):
        missing_prompts.append("退款**原因**（例如：寄错商品、少发、商品破损、质量问题或不想要）")

    summary = f"当前已记录：订单 `{order_id}`，商品「{state['product_name']}」"
    if state.get("quantity"):
        summary += f"，数量 {state['quantity']} 件"
    if state.get("reason_code"):
        summary += f"，原因：{REASON_LABELS.get(state['reason_code'], state['reason_code'])}"
    lines.append(summary + "。")
    lines.append("为了继续办理，请再补充一下：" + "、".join(missing_prompts) + "。")

    return {"stage": "collecting", "messages": [AIMessage(content="\n".join(lines))]}


async def handle_confirmation(state: AftersalesState, config: RunnableConfig) -> dict[str, Any]:
    """节点 4：提交前确认门禁——由工作流生成并持久化 request_id，汇总申请信息请用户做最终确认。"""
    if state.get("stage") == "submitted" and state.get("submitted_ticket"):
        t = state["submitted_ticket"]
        reply = (
            f"上一笔售后工单 `{t.get('ticketId')}` 已为您提交成功（幂等请求号 `{t.get('requestId')}`），无需重复确认。\n"
            "如果您需要申请另一笔订单或商品的退款，请直接告诉我订单号或商品信息。"
        )
        return {"messages": [AIMessage(content=reply)]}

    confirmed = state.get("user_confirmed")
    if confirmed is False:
        reply = (
            "好的，已为您暂缓/取消本次提交（数据库未创建任何工单）。"
            "您可以直接告诉我需要修改哪一项（订单号、商品、数量或原因），我们继续处理。"
        )
        return {
            "stage": "cancelled",
            "user_confirmed": False,
            "messages": [AIMessage(content=reply)],
        }

    # 首次进入确认阶段（或修改槽位后重新进入确认）：由工作流生成并保存唯一 request_id！
    request_id = state.get("request_id") or _generate_request_id()
    trace_id = ensure_trace_id(state.get("trace_id"), config)
    logger.info(
        "[traceId=%s] handle_confirmation prepared requestId=%s orderId=%s",
        trace_id,
        request_id,
        state.get("order_id"),
    )
    order_id = state["order_id"]
    product_name = state["product_name"]
    quantity = state["quantity"]
    reason_code = state["reason_code"]
    reason_label = REASON_LABELS.get(reason_code or "", reason_code or "")
    unit_price = state.get("unit_price_cents") or 0
    est_amount_cents = unit_price * (quantity or 0)
    est_amount_yuan = est_amount_cents / 100

    # 动态拉取后端退款规则，提前告知用户是否预计触发人工审核（最终仍以 Java 后端权威裁决为准）
    rules_res = await fetch_partial_refund_rules(trace_id=trace_id, config=config)
    expected_review_reasons = _evaluate_expected_review_reasons(
        amount_cents=est_amount_cents,
        reason_code=reason_code,
        delivered_at=state.get("order_delivered_at"),
        rules=rules_res.get("rules") if rules_res.get("ok") else None,
    )

    lines = [
        "请核对以下部分退款申请信息：",
        f"- 订单号：`{order_id}`",
        f"- 商品：{product_name}",
        f"- 数量：{quantity} 件",
        f"- 预计退款金额：¥{est_amount_yuan:.2f}（最终金额以系统核定为准）",
        f"- 退款原因：{reason_label}",
        f"- 申请单幂等标识：`{request_id}`",
    ]
    if expected_review_reasons:
        lines.append(
            f"- 预计审核方式：**需人工审核**（触发原因：{_format_review_reasons(','.join(expected_review_reasons))}）"
        )
        lines.append(
            "- 审核提醒：提交后工单将进入 **待人工审核** 状态（先预占额度，人工审核通过后再进入退款），最终状态以系统核定为准。"
        )
    lines.append("")
    lines.append("信息无误请回复 **“确认”** 正式提交工单；如需修改或放弃请回复 **“取消”**。")

    reply = "\n".join(lines)
    return {
        "stage": "confirming",
        "request_id": request_id,
        "user_confirmed": None,
        "retry_count": 0,
        "recovery_action": None,
        "messages": [AIMessage(content=reply)],
    }


def _format_ticket_success_message(
    ticket: dict[str, Any],
    product_name: str,
    *,
    recovered_from_timeout: bool = False,
    retry_count: int = 0,
) -> str:
    """统一格式化建单成功（含反查恢复成功与有限重试成功）后的中文展示卡片。"""
    refund_yuan = (ticket.get("refundAmountCents") or 0) / 100
    status_code = str(ticket.get("status", ""))
    status_label = TICKET_STATUS_LABELS.get(status_code, status_code)
    is_pending_review = status_code == "PENDING_REVIEW" or bool(ticket.get("reviewRequired"))

    if recovered_from_timeout:
        header = (
            "售后工单已提交成功（超时后按原幂等单号反查确认已建单，当前状态：**待人工审核**）！详情如下："
            if is_pending_review
            else "售后工单已提交成功（超时后按原幂等单号反查确认已建单）！详情如下："
        )
    elif retry_count > 0:
        header = (
            f"售后工单已提交成功（反查未建单后，使用同一幂等单号第 {retry_count} 次安全重试成功，当前状态：**待人工审核**）！详情如下："
            if is_pending_review
            else f"售后工单已提交成功（反查未建单后，使用同一幂等单号第 {retry_count} 次安全重试成功）！详情如下："
        )
    else:
        header = (
            "售后工单已提交成功（当前状态：**待人工审核**）！详情如下："
            if is_pending_review
            else "售后工单已提交成功！详情如下："
        )

    lines = [
        header,
        f"- 工单号：`{ticket.get('ticketId')}`",
        f"- 幂等请求号：`{ticket.get('requestId')}`",
        f"- 订单号：`{ticket.get('orderId')}`",
        f"- 商品：{product_name}（`{ticket.get('orderItemId')}`）× {ticket.get('quantity')} 件",
        f"- 核定退款金额：**¥{refund_yuan:.2f}**",
        f"- 工单状态：**{status_label}**（`{status_code}`）",
    ]
    if is_pending_review:
        lines.append(
            f"- 人工审核触发原因：{_format_review_reasons(ticket.get('reviewReason'))}"
        )
        lines.append(
            "- 后续说明：人工审核通过后将进入退款流程；若审核拒绝，预占额度将自动释放退回。"
        )
    if recovered_from_timeout:
        lines.append(
            "- 恢复说明：提交时虽遇连接超时，但系统优先通过只读接口按原 `request_id` 反查确认后端已建单，未发起重复写请求，绝无重复扣减额度。"
        )
    return "\n".join(lines)


async def submit_ticket(state: AftersalesState, config: RunnableConfig) -> dict[str, Any]:
    """节点 5：仅在 user_confirmed == True（或恢复节点触发同键重试）时触发，调 MCP 创建工单。"""
    user_id = _resolve_user_id(state, config)
    request_id = state.get("request_id") or _generate_request_id()
    trace_id = ensure_trace_id(state.get("trace_id"), config)
    order_id = str(state["order_id"])
    order_item_id = str(state["order_item_id"])
    product_name = state.get("product_name") or order_item_id
    quantity = int(state["quantity"] or 1)
    reason_code = str(state["reason_code"])
    reason_detail = state.get("reason_detail") or REASON_LABELS.get(reason_code, reason_code)
    retry_count = int(state.get("retry_count") or 0)

    logger.info(
        "[traceId=%s] submit_ticket requestId=%s orderId=%s retry=%d",
        trace_id,
        request_id,
        order_id,
        retry_count,
    )

    res = await submit_aftersales_ticket(
        request_id=request_id,
        user_id=user_id,
        order_id=order_id,
        order_item_id=order_item_id,
        quantity=quantity,
        reason_code=reason_code,
        reason_detail=reason_detail,
        trace_id=trace_id,
        config=config,
    )
    outcome = res["outcome"]

    if outcome == "OK" and isinstance(res.get("ticket"), dict):
        ticket = res["ticket"]
        logger.info(
            "[traceId=%s] submit_ticket succeeded ticketId=%s requestId=%s status=%s",
            res.get("traceId") or trace_id,
            ticket.get("ticketId"),
            request_id,
            ticket.get("status"),
        )
        reply = _format_ticket_success_message(
            ticket,
            product_name,
            recovered_from_timeout=False,
            retry_count=retry_count,
        )
        return {
            "stage": "submitted",
            "request_id": request_id,
            "trace_id": res.get("traceId") or trace_id,
            "submitted_ticket": ticket,
            "last_tool_outcome": outcome,
            "error_message": None,
            "messages": [AIMessage(content=reply)],
        }

    # 提交超时或网络未明：保留同一个 request_id，不直接向用户报错，交由 recover_submit 优先反查！
    if outcome in ("TOOL_TIMEOUT", "BACKEND_UNAVAILABLE"):
        logger.warning(
            "[traceId=%s] submit_ticket uncertain (%s), routing to recover_submit for requestId=%s (retry=%d)",
            trace_id,
            outcome,
            request_id,
            retry_count,
        )
        return {
            "stage": "submit_timeout",
            "request_id": request_id,
            "trace_id": res.get("traceId") or trace_id,
            "last_tool_outcome": outcome,
            "error_message": res.get("message"),
        }

    # 业务明确拒绝（例如确认期间并发退款导致额度不足 409 INSUFFICIENT_REFUND_QUOTA）
    # 此时事务已回滚未落库，重置确认状态与 request_id，引导用户调整参数
    reset_updates: dict[str, Any] = {
        "stage": "collecting",
        "user_confirmed": None,
        "request_id": None,
        "retry_count": 0,
        "recovery_action": None,
        "last_tool_outcome": outcome,
        "error_message": res.get("message"),
    }
    if outcome == "INSUFFICIENT_QUOTA":
        reset_updates["quantity"] = None
        reply = (
            f"抱歉，提交工单未通过额度校验：{res.get('message')}。\n"
            "您可以告诉我调整后的退款件数，我们重新核对后再提交。"
        )
    else:
        reply = f"抱歉，售后工单未能创建：{res.get('message')}。"
    reset_updates["messages"] = [AIMessage(content=reply)]
    return reset_updates


def route_after_submit(
    state: AftersalesState,
) -> Literal["recover_submit", "__end__"]:
    """建单节点后的分流：超时/服务未明 → recover_submit 优先反查；其余（成功或明确业务拒绝）→ 结束本轮。"""
    if state.get("stage") == "submit_timeout":
        return "recover_submit"
    return END


async def recover_submit(state: AftersalesState, config: RunnableConfig) -> dict[str, Any]:
    """节点 6（第 11 天核心）：提交超时恢复——优先按原 request_id 反查，必要时同键有限重试。

    分支决策：
    1. 反查 OK（已经建单）→ 直接回填 submitted_ticket，绝不重复 POST 建单；
    2. 反查 TICKET_NOT_FOUND 且 retry_count < max_retries → 携同一 request_id 重试 submit_ticket；
    3. 反查 TICKET_NOT_FOUND 且 retry_count >= max_retries → 停止自动重试（防重试风暴），进入 submit_uncertain；
    4. 反查本身超时/不可用 → 无法确认是否已建单，绝不盲目写重试，锁定原 request_id 进入 submit_uncertain。
    """
    request_id = str(state.get("request_id") or "")
    trace_id = ensure_trace_id(state.get("trace_id"), config)
    product_name = state.get("product_name") or str(state.get("order_item_id") or "商品")
    retry_count = int(state.get("retry_count") or 0)
    configurable = config.get("configurable") or {}
    max_retries = int(
        configurable.get(
            "max_submit_retries",
            state.get("max_retries", DEFAULT_MAX_SUBMIT_RETRIES),
        )
    )

    logger.info(
        "[traceId=%s] recover_submit: querying ticket by original requestId=%s (retry=%d/%d)",
        trace_id,
        request_id,
        retry_count,
        max_retries,
    )

    lookup = await query_ticket_by_request_id(
        request_id,
        trace_id=trace_id,
        config=config,
    )
    outcome = lookup["outcome"]

    # 分支 A：反查命中 → 后端其实已经建单成功！直接恢复，无需重复提交
    if outcome == "OK" and isinstance(lookup.get("ticket"), dict):
        ticket = lookup["ticket"]
        logger.info(
            "[traceId=%s] recover_submit: FOUND existing ticketId=%s for requestId=%s, skipping retry",
            trace_id,
            ticket.get("ticketId"),
            request_id,
        )
        reply = _format_ticket_success_message(
            ticket,
            product_name,
            recovered_from_timeout=True,
        )
        return {
            "stage": "submitted",
            "request_id": request_id,
            "trace_id": lookup.get("traceId") or trace_id,
            "submitted_ticket": ticket,
            "retry_count": retry_count,
            "max_retries": max_retries,
            "recovery_action": "RECOVERED_BY_LOOKUP",
            "last_tool_outcome": "OK",
            "error_message": None,
            "messages": [AIMessage(content=reply)],
        }

    # 分支 B：反查明确未找到，且仍有重试额度 → 携带同一个 request_id 发起有限次幂等重试
    if outcome == "TICKET_NOT_FOUND" and retry_count < max_retries:
        next_retry = retry_count + 1
        logger.info(
            "[traceId=%s] recover_submit: TICKET_NOT_FOUND for requestId=%s, retrying (%d/%d) with SAME requestId",
            trace_id,
            request_id,
            next_retry,
            max_retries,
        )
        return {
            "stage": "retrying_submit",
            "request_id": request_id,
            "trace_id": lookup.get("traceId") or trace_id,
            "retry_count": next_retry,
            "max_retries": max_retries,
            "recovery_action": "RETRY_SAME_REQUEST_ID",
            "last_tool_outcome": outcome,
        }

    # 分支 C：反查明确未找到，但已达到最大自动重试次数 → 停止自动重试，防止重试风暴
    if outcome == "TICKET_NOT_FOUND":
        logger.warning(
            "[traceId=%s] recover_submit: retry budget exhausted (%d/%d) for requestId=%s",
            trace_id,
            retry_count,
            max_retries,
            request_id,
        )
        reply = (
            f"提交售后工单时连接超时，系统已按原幂等单号 `{request_id}` 优先反查并确认**暂未查到工单**。\n"
            f"本轮已使用同一幂等单号重试 {retry_count}/{max_retries} 次仍未成功，为避免重试风暴已停止继续自动重试。\n"
            f"- 下一步建议：系统已为您锁定原幂等单号 `{request_id}`，**请勿更换单号重复发起新申请**；"
            "您可以稍后回复 **“确认”** 让系统先用同一单号再次反查并重试，或凭此单号联系人工客服处理。"
        )
        return {
            "stage": "submit_uncertain",
            "request_id": request_id,
            "trace_id": lookup.get("traceId") or trace_id,
            "user_confirmed": None,
            "retry_count": retry_count,
            "max_retries": max_retries,
            "recovery_action": "RETRY_EXHAUSTED",
            "last_tool_outcome": outcome,
            "error_message": "重试次数已达上限，暂未查到对应工单",
            "messages": [AIMessage(content=reply)],
        }

    # 分支 D：反查本身也超时或服务不可用 → 无法确认是否已建单，绝不盲目写重试
    logger.warning(
        "[traceId=%s] recover_submit: lookup failed (%s) for requestId=%s, halting safely",
        trace_id,
        outcome,
        request_id,
    )
    reply = (
        f"提交售后工单时连接超时，且系统按原幂等单号 `{request_id}` 反查工单状态时同样超时或服务暂不可用（{lookup.get('message')}）。\n"
        f"- 当前状态：**未知（无法确认后端是否已建单）**。\n"
        f"- 下一步建议：为确保绝不重复建单，系统已停止盲目重试并锁定原幂等单号 `{request_id}`；"
        "请稍后回复 **“确认”** 重新反查，或凭此单号联系人工客服核实。"
    )
    return {
        "stage": "submit_uncertain",
        "request_id": request_id,
        "trace_id": lookup.get("traceId") or trace_id,
        "user_confirmed": None,
        "retry_count": retry_count,
        "max_retries": max_retries,
        "recovery_action": "LOOKUP_FAILED",
        "last_tool_outcome": outcome,
        "error_message": lookup.get("message"),
        "messages": [AIMessage(content=reply)],
    }


def route_after_recover(
    state: AftersalesState,
) -> Literal["submit_ticket", "__end__"]:
    """恢复节点后的分流：需要同键重试 → 回到 submit_ticket；已恢复或停止重试 → 结束本轮。"""
    if state.get("stage") == "retrying_submit":
        return "submit_ticket"
    return END


# ============================================================================
# 积木 4：组装并编译 StateGraph
# ============================================================================
def build_aftersales_graph() -> StateGraph:
    builder = StateGraph(AftersalesState)
    builder.add_node("extract_slots", extract_slots)
    builder.add_node("lookup_order_and_item", lookup_order_and_item)
    builder.add_node("ask_clarification", ask_clarification)
    builder.add_node("handle_confirmation", handle_confirmation)
    builder.add_node("submit_ticket", submit_ticket)
    builder.add_node("recover_submit", recover_submit)

    builder.set_entry_point("extract_slots")
    builder.add_conditional_edges(
        "extract_slots",
        route_after_extract,
        {
            "lookup_order_and_item": "lookup_order_and_item",
            "handle_confirmation": "handle_confirmation",
            "submit_ticket": "submit_ticket",
            "recover_submit": "recover_submit",
        },
    )
    builder.add_conditional_edges(
        "lookup_order_and_item",
        route_after_lookup,
        {
            "ask_clarification": "ask_clarification",
            "handle_confirmation": "handle_confirmation",
        },
    )
    builder.add_conditional_edges(
        "submit_ticket",
        route_after_submit,
        {
            "recover_submit": "recover_submit",
            END: END,
        },
    )
    builder.add_conditional_edges(
        "recover_submit",
        route_after_recover,
        {
            "submit_ticket": "submit_ticket",
            END: END,
        },
    )
    builder.add_edge("ask_clarification", END)
    builder.add_edge("handle_confirmation", END)
    return builder


aftersales_agent = build_aftersales_graph().compile()
