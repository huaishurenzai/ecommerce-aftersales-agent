"""Bound model input independently of the transcript retained for the conversation UI."""
from langchain_core.messages import HumanMessage, SystemMessage

RECENT_TURNS = 6
MAX_INPUT_UNITS = 2048
MAX_TURN_BYTES = 1024
FRAMING_RESERVE = 112
TOPICS = {"balance": "可退额度", "history": "退款记录", "policy": "售后规则", "diagnosis": "退款异常"}
STAGES = {
    "collecting": "补充信息", "clarifying": "选择商品或订单", "confirming": "核对申请",
    "submitted": "已提交", "cancelled": "已取消", "submit_uncertain": "核实提交结果",
    "ineligible": "暂不可申请",
}


def remember_turn(state: dict) -> dict:
    """Fold old events into counts and the last successfully queried order."""
    memory = dict(state.get("conversation_memory") or {})
    recent = list(memory.get("recent", []))
    inquiry = state.get("last_inquiry")
    if inquiry is not None:
        intents = inquiry["intents"]
        event = "查询" + "、".join(TOPICS[name] for name in intents) if intents else "澄清咨询"
        scoped = [name for name in intents if name != "policy"]
        if scoped:
            # A failed or ambiguous query invalidates the previous reference.
            memory["order"] = state.get("inquiry_order")
            memory["topics"] = scoped if memory["order"] else []
    elif state.get("paused"):
        event = "暂停申请"
    elif state.get("needs_reason_choice"):
        event = "核实原因"
    else:
        event = STAGES.get(state.get("stage"), "补充信息")
    recent.append(event)
    if len(recent) > RECENT_TURNS:
        counts = dict(memory.get("counts", {}))
        oldest = recent.pop(0)
        counts[oldest] = counts.get(oldest, 0) + 1
        memory["counts"] = counts
    memory["recent"] = recent
    return {"conversation_memory": memory}


def recap(state: dict) -> str:
    memory = state.get("conversation_memory") or {}
    lines = []
    counts = memory.get("counts", {})
    if counts:
        lines.append("较早的对话：" + "，".join(f"{k} {v} 次" for k, v in counts.items()) + "。")
    if memory.get("recent"):
        lines.append("最近几轮：" + "、".join(memory["recent"]) + "。")
    if memory.get("order"):
        topics = "、".join(TOPICS[name] for name in memory["topics"])
        lines.append(f"上次查询的是 {memory['order']} 的{topics}。回复“再查一次”可获取最新结果。")
    if state.get("order_id"):
        lines.append(f"申请订单为 {state['order_id']}。")
    return "\n".join(lines) or "当前会话还没有可回顾的内容。"


def input_units(messages: list) -> int:
    """Estimate token load by UTF-8 byte count with a reserve for two message frames."""
    return FRAMING_RESERVE + sum(len(m.content.encode("utf8")) for m in messages)


def model_messages(prompt: str, text: str, state: dict | None = None) -> list:
    """Keep the instructions and current utterance intact. Add recent events newest first."""
    if len(text.encode("utf8")) > MAX_TURN_BYTES:
        raise ValueError("本轮输入超过长度限制")
    messages = [SystemMessage(content=prompt), HumanMessage(content=text)]
    if input_units(messages) > MAX_INPUT_UNITS:
        raise ValueError("模型输入超过预算")
    if not state:
        return messages
    memory = state.get("conversation_memory") or {}
    counts = memory.get("counts", {})
    older = sum(counts.values())
    inquiries = sum(n for event, n in counts.items() if event.startswith("查询"))
    sections = [
        f"申请阶段：{state.get('stage', 'collecting')}，已选商品：{bool(state.get('order_item_id'))}，"
        f"已填数量：{bool(state.get('quantity'))}。",
    ]
    if older:
        sections.append(f"早期共{older}轮，其中咨询{inquiries}轮。")
    for i, event in enumerate(reversed(memory.get("recent", []))):
        sections.append(f"上一轮：{event}。" if i == 0 else f"再前一轮：{event}。")
    for section in sections:
        if input_units(messages) + len(section.encode("utf8")) > MAX_INPUT_UNITS:
            break
        messages[0] = SystemMessage(content=messages[0].content + section)
    return messages
