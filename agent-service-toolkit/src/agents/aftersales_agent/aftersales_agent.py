"""使用 LangGraph 管理售后咨询、申请修改、买家确认与提交结果查询。"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Literal
from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, MessagesState, StateGraph

from agents.aftersales_agent.context import MAX_TURN_BYTES, model_messages, recap, remember_turn
from agents.aftersales_agent.inquiry import ORDER_ID, order_inquiry, policy_inquiry, merge_inquiry, make_plan
from agents.aftersales_agent.execution import observe, invoke_model
from agents.aftersales_agent.mcp_client import (
    ensure_trace_id,
    fetch_order_detail,
    fetch_order_refund_history,
    fetch_partial_refund_rules,
    fetch_user_orders,
    query_ticket_by_request_id,
    submit_aftersales_ticket,
)
from agents.aftersales_agent.reasons import accept_candidate, reason_signals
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
    "CANCELLED": "已取消（预占已释放）",
}

REVIEW_REASON_LABELS: dict[str, str] = {
    "R1_HIGH_AMOUNT": "单笔申请金额超过自动审批上限",
    "R2_SENSITIVE_REASON": "退款原因（破损/质量问题）需人工核验凭证",
    "R3_EXTENDED_WINDOW": "超出 7 天无理由期（处于 8~15 天售后窗内）",
}

_ORDER_ID_PATTERN = ORDER_ID
_UUID_PATTERN = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)
_CHINESE_NUM_MAP = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5}


def _generate_request_id() -> str:
    """由工作流生成唯一幂等键 request_id，并保存在 State（Checkpointer）中。"""
    return f"req-{uuid4().hex[:12]}"


def _resolve_user_id(state: AftersalesState, config: RunnableConfig) -> str:
    """退款接口传入已验证的业务账号。通用演示服务的匿名 UUID 使用默认演示账号。"""
    raw = (config.get("configurable") or {}).get("user_id") or state.get("user_id")
    if not raw or _UUID_PATTERN.fullmatch(str(raw).strip()):
        return DEFAULT_USER_ID
    return str(raw).strip()


# ============================================================================
# MessagesState 保存对话历史，检查点按 thread_id 保存申请字段。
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
    quoted_amount_cents: int | None
    manual_review: bool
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
    context_reply: bool
    paused: bool
    pending_inquiry: list[str]
    inquiry_order: str | None
    order_answer: dict | None
    policy_answer: dict | None
    needs_extraction: bool
    inquiry_plan: dict[str, Any] | None
    last_inquiry: dict[str, Any] | None
    reason_candidate: str | None
    needs_reason_choice: bool
    conversation_memory: dict[str, Any]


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
    if re.fullmatch(r"(确认申请|我确认|确定退|行，麻烦帮我办了吧|帮我提交吧|(?:行，)?就这么退吧)[。！!~～]?", normalized):
        return True
    return None


def _parse_quantity(text: str) -> int | None:
    # 排除“第1个/第2单/选1”这类选候选项的表达，避免误识别成数量
    cleaned = re.sub(r"(第\s*[1-9一二两三四五]\s*[个项件款单笔]?|选\s*[1-9])", "", text)
    m = re.search(r"(?<!\d)([1-9]\d*)\s*(件|个|双|套|只)", cleaned)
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


async def _classify_reason(text: str, config: RunnableConfig) -> str | None:
    """订单信息已明确时，仅向模型询问原因类别。"""
    opts = config.get("configurable") or {}
    if opts.get("disable_llm_extraction"):
        return None
    labels = {"错发": "WRONG_ITEM", "缺件": "MISSING_ITEM", "意愿": "DISLIKED",
              "破损": "DAMAGED", "质量": "QUALITY_ISSUE"}
    prompt = (
        "阅读买家的描述，判断退货原因。只输出一个类别名。"
        "收到的货与下单内容不同选错发，数量不足选缺件，个人原因选意愿，"
        "物品有物理损伤选破损，功能或品质问题选质量。信息不足选未知。"
        "示例：包装内少一个配件→缺件；商品外壳被压碎→破损；"
        "买多了→意愿；买蓝色收到红色→错发；无法正常工作→质量。"
    )
    try:
        model = get_model(opts.get("model", settings.DEFAULT_MODEL)).with_config(tags=["skip_stream"])
        result = await invoke_model(model, model_messages(prompt, text),
                                     config=config, temperature=0, max_tokens=8)
        answer = str(result.content).strip()
        return labels.get(answer.strip("。！"))
    except Exception as exc:
        if opts.get("evaluation_mode"):
            raise
        logger.debug("Reason classification unavailable: %s", exc)
    return None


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
        '- order_id: 订单号字符串，格式为 ORD 加连字符、8 位数字、连字符和 3 位数字\n'
        '- product_query: 用户提到的商品名称或颜色/规格关键词，如 "保温杯"、"白色保温杯"\n'
        "- quantity: 退款件数整数，如 1\n"
        '- reason_code: 必须是 "WRONG_ITEM"|"MISSING_ITEM"|"DISLIKED"|"DAMAGED"|"QUALITY_ISSUE"|null\n'
        "- confirmed: 仅当当前处于 confirming 阶段且用户明确确认填 true、明确取消填 false，否则 null\n"
    )
    try:
        model_name = configurable.get("model", settings.DEFAULT_MODEL)
        model = get_model(model_name).with_config(tags=["skip_stream"])
        if configurable.get("evaluation_mode"):
            model = model.bind(temperature=0)
        resp = await invoke_model(model,
            model_messages(prompt, user_text, state),
            config=config,
        )
        raw = resp.content if isinstance(resp.content, str) else str(resp.content)
        m = re.search(r"\{[\s\S]*\}", raw)
        if not m:
            return {}
        parsed = json.loads(m.group(0))
        return parsed if isinstance(parsed, dict) else {}
    except Exception as exc:  # noqa: BLE001
        if configurable.get("evaluation_mode"):
            raise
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


def _clear_application() -> dict[str, Any]:
    fields = (
        "order_id", "order_status", "order_delivered_at", "order_available_amount_cents",
        "order_item_id", "product_name", "product_query", "unit_price_cents", "quantity",
        "reason_code", "reason_detail", "ineligible_reason", "user_confirmed", "request_id",
        "submitted_ticket", "recovery_action", "last_tool_outcome", "error_message",
    )
    return {**dict.fromkeys(fields), "stage": "collecting", "retry_count": 0, "paused": False,
            "candidate_orders": [], "candidate_items": [], "refund_history": [],
            "conversation_memory": {}, "pending_inquiry": [], "inquiry_order": None,
            "reason_candidate": None, "needs_reason_choice": False}


def _reason_menu() -> str:
    choices = "、".join(f"{n} {label}" for n, label in enumerate(REASON_LABELS.values(), 1))
    return f"退款原因会影响审核方式。请选择实际原因并回复编号：{choices}。选择后再核对申请。"


async def _conversation_command(state, text, user_id, trace_id, config):
    """只读操作保留草稿，恢复时重新校验订单并展示申请信息。"""
    stage = state.get("stage", "collecting")
    command = text.strip().rstrip("。！!，,？? ")
    active = stage not in ("submitted", "cancelled", "submit_uncertain") and any(
        state.get(k) for k in ("order_id", "product_query", "quantity", "reason_code",
                               "candidate_orders", "candidate_items")
    )

    def reply(message, **changes):
        return {"context_reply": True, "messages": [AIMessage(content=message)], **changes}

    if stage == "submit_uncertain" and _parse_confirmation_intent(command) is not True:
        return reply(f"请求 {state.get('request_id')} 的结果仍待核实。请回复“确认”按原请求号查询，"
                     "核实前无法取消或修改这笔申请。")
    if re.fullmatch(r"(请|帮我|麻烦)?(取消|撤销|放弃)(这笔|本次|当前|刚才的|这次)?(退款|售后)?(申请|提交|工单)?|算了|不用了|不退了", command):
        if stage == "submitted":
            return reply("工单已经提交，取消草稿无法撤回已提交的工单。")
        changes = _clear_application()
        changes.update(stage="cancelled", user_confirmed=False, trace_id=None)
        return reply("已取消本次申请。如需重新办理，请提供新的申请信息。", **changes)
    if command in ("暂停申请", "暂停", "先暂停", "稍后继续", "先放一放", "先不提交", "先别提交", "先不退了"):
        if not active:
            return reply("当前没有可暂停的申请。")
        return reply("已保存申请，回复“继续申请”即可恢复。", paused=True, user_confirmed=None)
    if command in ("恢复", "继续上次申请", "继续", "继续办理", "继续申请", "继续退款", "恢复申请", "恢复上次申请", "接着办"):
        if not active:
            return reply("当前没有未提交的申请，请提供订单和商品信息。")
        return {"paused": False, "user_confirmed": None}
    if state.get("paused") and _parse_confirmation_intent(command) is True:
        return {"paused": False, "user_confirmed": None}
    if stage == "cancelled" and _parse_confirmation_intent(command) is True:
        return reply("上一笔申请已取消，请重新提供订单和商品信息。")

    if command in ("回顾对话", "刚才查过什么", "回顾本次申请", "总结一下刚才的对话"):
        summary = recap(state)
        if active:
            product = state.get("product_name") or "待选择"
            qty = f"{state['quantity']} 件" if state.get("quantity") else "待填写"
            reason = REASON_LABELS.get(state.get("reason_code"), "待核实")
            summary += f"\n商品：{product}，数量：{qty}，退款原因：{reason}。回复“继续申请”可重新核对。"
        return reply(summary, paused=active, user_confirmed=None)
    if command in ("再查一次", "再查一下刚才那笔", "再查一下上次那单", "重新查询上次的订单"):
        memory = state.get("conversation_memory") or {}
        if not memory.get("order") or not memory.get("topics"):
            return reply("请提供需要查询的订单号和查询内容。", paused=active, user_confirmed=None)
        return {"inquiry_plan": {"intents": memory["topics"], "source": "memory", "order": memory["order"]},
                "paused": active, "user_confirmed": None}

    plan = await make_plan(text.strip(), state, config)
    if plan is not None:
        return {"inquiry_plan": plan, "paused": active, "user_confirmed": None,
                "inquiry_order": state.get("inquiry_order")}
    if active and command in ("改一下", "修改", "修改申请", "不对", "我要修改", "先别提交"):
        return reply("请说明要修改的订单、商品、数量或原因。修改后会重新请您确认。", paused=True)
    if state.get("needs_reason_choice") and state.get("order_item_id") and state.get("quantity"):
        if _parse_confirmation_intent(command) is True or re.search("好像|不确定|说不准|不清楚|不知道", command):
            return reply(_reason_menu(), user_confirmed=None)
        choice = re.fullmatch(r"(?:选|原因)?\s*([1-5])(?:号)?", command)
        if choice:
            code = tuple(REASON_LABELS)[int(choice.group(1)) - 1]
            return {"reason_code": code, "reason_detail": state.get("reason_detail") or REASON_LABELS[code],
                    "needs_reason_choice": False, "reason_candidate": None, "request_id": None,
                    "user_confirmed": None, "paused": False, "stage": "collecting"}
    return None


async def route_turn(state: AftersalesState, config: RunnableConfig) -> dict[str, Any]:
    """Resolve conversation commands and plan independent read operations."""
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

    if state.get("user_id") and state["user_id"] != user_id:
        raise ValueError("此会话属于其他业务用户，请选择自己的会话。")
    if len(user_text.encode("utf8")) > MAX_TURN_BYTES:
        return {"needs_extraction": False, "context_reply": True, "inquiry_plan": None, "last_inquiry": None,
                "user_id": user_id, "user_confirmed": None,
                "paused": current_stage == "confirming" or bool(state.get("paused")),
                "messages": [AIMessage(content="消息过长，请分段发送订单、商品、件数和退款原因。申请内容保持不变。")]}
    updates.update(context_reply=False, paused=False, pending_inquiry=[], inquiry_plan=None,
                   inquiry_order=None, last_inquiry=None)
    command = await _conversation_command(state, user_text, user_id, trace_id, config)
    if command is not None:
        return {**updates, **command, "needs_extraction": False}
    return {"needs_extraction": True}


def next_step(state):
    if state.get("needs_extraction"):
        return "extract_slots"
    plan = state.get("inquiry_plan")
    if not plan:
        return "remember_turn" if state.get("context_reply") else route_after_extract(state)
    intents = plan["intents"]
    if "policy" not in intents:
        return "order_inquiry"
    if len(intents) == 1:
        return "policy_inquiry"
    return ["order_inquiry", "policy_inquiry"]


async def extract_slots(state: AftersalesState, config: RunnableConfig) -> dict[str, Any]:
    """Extract refund fields after command routing and account checks."""
    user_id = _resolve_user_id(state, config)
    user_text = _get_latest_user_text(state)
    current_stage = state.get("stage", "collecting")
    trace_id = ensure_trace_id(state.get("trace_id"), config)
    updates = dict(user_id=user_id, trace_id=trace_id, error_message=None, ineligible_reason=None)
    updates.update(context_reply=False, paused=False, pending_inquiry=[], inquiry_plan=None,
                   inquiry_order=None, last_inquiry=None, needs_extraction=False)
    base_state = dict(state)
    order_match = _ORDER_ID_PATTERN.search(user_text)
    other_order = (order_match and state.get("order_id")
                   and order_match.group().upper() != state["order_id"])
    restart = re.search(r"重新申请|另开一笔|新开一笔|换一单|另一笔申请", user_text)
    if current_stage == "submitted" and _parse_confirmation_intent(user_text) is True:
        return updates
    if current_stage in ("submitted", "cancelled") or other_order or restart:
        updates.update(_clear_application())
        updates["trace_id"] = ensure_trace_id(None, config)
        base_state.update(updates)
        current_stage = "collecting"

    # 修正句只解析替换后的内容，避免先选中被否定的商品或数量。
    original_text = user_text
    parts = re.split(r"(?:改为|改成|换成|改退|换退|而是|还是退|实际是|应该是)", user_text, maxsplit=1)
    if len(parts) > 1 and parts[-1].strip():
        user_text = parts[-1].strip()
    user_text = re.sub(r"^(?:不是|不要|别退)[^，,。]+[，,。]\s*(?:是|我要退|要退|退)?", "", user_text)
    user_text = re.sub(r"^(?:数量|件数)(?:调整为|改到|是|为)?\s*", "", user_text)
    if re.fullmatch(r"[1-9]\d*|[一二两三四五]", user_text) and base_state.get("order_item_id"):
        user_text += "件"
    if re.search(r"(?<!\d)(?:0|零|-\d+)\s*(?:件|个|双|套|只)", user_text):
        return {**updates, "context_reply": True, "user_confirmed": None,
                "quantity": None, "request_id": None, "stage": "collecting",
                "messages": [AIMessage(content="请提供大于零的退货件数。")]}
    if current_stage == "confirming" and re.search(r"不确认|别提交|不要提交|暂不提交|不提交|等一下", user_text):
        return {**updates, "context_reply": True, "paused": True, "user_confirmed": None,
                "messages": [AIMessage(content="已暂停提交，可修改申请或回复“继续申请”。")]}

    # 1. 如果上一轮在等用户确认（或提交超时后用户再次确认重试），优先识别明确的确认意图
    confirm_flag: bool | None = None
    if current_stage in ("confirming", "submit_uncertain"):
        confirm_flag = _parse_confirmation_intent(original_text)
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
    extracted_reason_code, signals, uncertain = reason_signals(user_text)
    if user_text != original_text and not signals and reason_signals(original_text)[1]:
        uncertain = True
    needs_choice = uncertain
    candidate = None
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
    if confirm_flag is False and not has_any_slot_change and not uncertain:
        return {**updates, "context_reply": True, "paused": True, "user_confirmed": None,
                "messages": [AIMessage(content="请说明要修改的内容，或回复“取消”清除申请。")]}

    if (extracted_order_id and extracted_product_query and extracted_qty
            and not extracted_reason_code and not uncertain
            and (signals or not base_state.get("reason_code"))):
        residual = _ORDER_ID_PATTERN.sub("", user_text).replace(extracted_product_query, "")
        residual = re.sub(r"(?:[0-9]+|[一二两三四五])\s*[件个双套只]|订单号?|单号|申请|退掉|退款?|可以吗", "", residual)
        residual = residual.strip("的里是掉想把我要，。？！,?！ ")
        if len(residual) >= 3:
            candidate = await _classify_reason(residual, config)
            if accept_candidate(candidate, signals):
                extracted_reason_code = candidate
            else:
                needs_choice = True

    # 4. 如果规则未提取到关键字段，调用 LLM 辅助抽取（有异常自动兜底，且对实体值做原文对齐校验防止幻觉污染 State）
    if not has_any_slot_change and not uncertain and _parse_confirmation_intent(user_text) is None:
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
            if cand_pq and _is_grounded_in_text(cand_pq, user_text) and not base_state.get("order_item_id"):
                extracted_product_query = cand_pq
            elif cand_pq:
                logger.debug(
                    "[traceId=%s] Ignoring ungrounded LLM product_query=%r for text=%r",
                    trace_id,
                    cand_pq,
                    user_text,
                )
        # 退款件数只采纳明确的数量表达，原因描述中的数字不能改写件数。
        value = llm_data.get("reason_code")
        if isinstance(value, str) and value in REASON_LABELS and (signals or not base_state.get("reason_code")):
            candidate = value
            if accept_candidate(candidate, signals) and not any(
                llm_data.get(k) is not None for k in ("order_id", "product_query", "quantity", "confirmed")
            ):
                extracted_reason_code = candidate
            else:
                needs_choice = True
    if signals and not extracted_reason_code:
        needs_choice = True
    if needs_choice:
        updates.update(reason_candidate=candidate, needs_reason_choice=True, reason_detail=user_text,
                       reason_code=None, request_id=None, user_confirmed=None)
    # 5. 合并新字段到 State。注意：一旦核心业务槽位发生变更，必须重置 user_confirmed 与 request_id！
    slot_mutated = needs_choice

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
        updates.update(reason_candidate=None, needs_reason_choice=False)
        if base_state.get("reason_code") != extracted_reason_code:
            slot_mutated = True
        updates["reason_code"] = extracted_reason_code
        updates["reason_detail"] = user_text.strip()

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
    """通过 MCP 查询订单，匹配商品并检查可退数量。"""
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
# 根据当前申请状态和用户确认结果选择后续操作。
# ============================================================================
def route_after_extract(
    state: AftersalesState,
) -> Literal["lookup_order_and_item", "handle_confirmation", "submit_ticket", "recover_submit", "__end__"]:
    """入口抽取后的第一道分流：
    - 已建单完结且用户误发重复确认 → handle_confirmation 友好提示，绝不重复提交
    - 处于超时未明态（submit_uncertain）且用户回复“确认” → 优先进入 recover_submit 按原 request_id 反查
    - 处于确认阶段（confirming）且用户明确回复“确认” → 放行进入 submit_ticket 正式调用 MCP 建单
    - 已答复的上下文指令直接结束本轮
    - 其余收集/澄清/修改情况 → 进入 lookup_order_and_item 查单核验
    """
    if state.get("context_reply"):
        return END
    stage = state.get("stage", "collecting")
    if stage == "submitted":
        return "handle_confirmation"

    if stage == "submit_uncertain" and _slots_ready_for_confirmation(state):
        if state.get("user_confirmed") is True:
            return "recover_submit"

    if stage == "confirming" and _slots_ready_for_confirmation(state):
        if state.get("user_confirmed") is True:
            return "submit_ticket"

    return "lookup_order_and_item"


def route_after_lookup(state: AftersalesState) -> Literal["ask_clarification", "handle_confirmation"]:
    """查单核验后的第二道分流：信息不全/有歧义/校验不通过 → 去追问；全部齐全 → 去生成 request_id 并请用户确认。"""
    if state.get("error_message"):
        return "ask_clarification"
    if not _slots_ready_for_confirmation(state):
        return "ask_clarification"
    return "handle_confirmation"


async def ask_clarification(state: AftersalesState, config: RunnableConfig) -> dict[str, Any]:
    """请买家补充信息、明确商品，或说明剩余可退额度。"""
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
    if state.get("needs_reason_choice") and state.get("quantity") and not state.get("reason_code"):
        lines.append(f"商品「{state['product_name']}」，申请 {state['quantity']} 件。")
        if state.get("reason_candidate") in REASON_LABELS:
            lines.append(f"我初步理解的原因是「{REASON_LABELS[state['reason_candidate']]}」，请核实。")
        lines.append(_reason_menu())
        return {"stage": "collecting", "messages": [AIMessage(content="\n".join(lines))]}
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
    """保存 request_id，并汇总申请信息供买家核对。"""
    if state.get("stage") == "submitted" and state.get("submitted_ticket"):
        t = state["submitted_ticket"]
        reply = (
            f"上一笔售后工单 `{t.get('ticketId')}` 已为您提交成功（幂等请求号 `{t.get('requestId')}`），无需重复确认。\n"
            "如果您需要申请另一笔订单或商品的退款，请直接告诉我订单号或商品信息。"
        )
        return {"messages": [AIMessage(content=reply)]}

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
    response = await fetch_partial_refund_rules(trace_id=trace_id, config=config, quote=dict(
        orderId=order_id, orderItemId=state["order_item_id"], userId=state["user_id"],
        quantity=quantity, reasonCode=reason_code))
    quote = response.get("rules") or {}
    if not response.get("ok") or not quote.get("amountCents"):
        return {"stage": "collecting", "request_id": None, "quoted_amount_cents": None,
                "messages": [AIMessage(content="暂时无法确认退款金额和期限，请重新核对订单。")]}
    est_amount_yuan = quote["amountCents"] / 100
    expected_review_reasons = quote["reviewReasons"]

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
    lines.append("信息无误请回复 **“确认”** 正式提交工单；可直接说明修改内容，回复“暂停”保留申请，回复“取消”清除申请。")

    reply = "\n".join(lines)
    return {
        "stage": "confirming",
        "quoted_amount_cents": quote["amountCents"],
        "manual_review": bool(expected_review_reasons),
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
    """通过 MCP 创建工单。恢复申请时使用原请求编号重试。"""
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
    """提交超时后，先按原 request_id 查询工单，必要时使用相同的编号重试。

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

    if outcome == "TICKET_NOT_FOUND" and configurable.get("lookup_only"):
        return {
            "stage": "confirming",
            "user_confirmed": None,
            "recovery_action": "REVIEW_REQUIRED",
            "messages": [AIMessage(content="暂未查到工单。请重新核对申请并授权后提交。")],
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
# 组装并编译 StateGraph。
# ============================================================================
def build_aftersales_graph() -> StateGraph:
    builder = StateGraph(AftersalesState)
    builder.add_node("extract_slots", observe("extract_slots", extract_slots))
    builder.add_node("route_turn", observe("route_turn", route_turn))
    builder.add_node("order_inquiry", observe("order_inquiry", order_inquiry))
    builder.add_node("policy_inquiry", observe("policy_inquiry", policy_inquiry))
    builder.add_node("merge_inquiry", observe("merge_inquiry", merge_inquiry))
    builder.add_conditional_edges("route_turn", next_step, [
        "extract_slots", "order_inquiry", "policy_inquiry", "remember_turn",
        "lookup_order_and_item", "handle_confirmation", "recover_submit", "submit_ticket"])
    builder.add_edge("order_inquiry", "merge_inquiry")
    builder.add_edge("policy_inquiry", "merge_inquiry")
    builder.add_node("remember_turn", observe("remember_turn", remember_turn))
    builder.add_edge("remember_turn", END)
    builder.add_edge("merge_inquiry", "remember_turn")
    builder.add_node("lookup_order_and_item", observe("lookup_order_and_item", lookup_order_and_item))
    builder.add_node("ask_clarification", observe("ask_clarification", ask_clarification))
    builder.add_node("handle_confirmation", observe("handle_confirmation", handle_confirmation))
    builder.add_node("submit_ticket", observe("submit_ticket", submit_ticket))
    builder.add_node("recover_submit", observe("recover_submit", recover_submit))

    builder.set_entry_point("route_turn")
    builder.add_conditional_edges(
        "extract_slots",
        route_after_extract,
        {
            END: "remember_turn",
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
            END: "remember_turn",
        },
    )
    builder.add_conditional_edges(
        "recover_submit",
        route_after_recover,
        {
            "submit_ticket": "submit_ticket",
            END: "remember_turn",
        },
    )
    builder.add_edge("ask_clarification", "remember_turn")
    builder.add_edge("handle_confirmation", "remember_turn")
    return builder


aftersales_agent = build_aftersales_graph().compile()
