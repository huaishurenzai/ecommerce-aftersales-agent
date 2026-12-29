"""买家自助退款与进度查询。"""

import time
from base64 import b64encode
from dataclasses import dataclass, field
from html import escape
from pathlib import Path

import streamlit as st

from refund_portal import PortalError, RefundSession, Review, Ticket, Turn

ASSETS = Path(__file__).with_name("refund_assets")
STATUS = {
    "PENDING_REVIEW": "待人工审核",
    "APPROVED": "审核通过，等待退款",
    "REFUNDED": "已退款",
    "REJECTED": "审核未通过",
    "CANCELLED": "已取消",
}
ICONS = {
    "bag": '<path d="M4 7h16l1 14H3L4 7Z"/><path d="M8 9V6a4 4 0 0 1 8 0v3"/>'
           '<path d="M9 15h5a2 2 0 0 1 0 4M11 13l-2 2 2 2"/>',
    "chat": '<path d="M3 14v-3a9 9 0 1 1 18 0v4a5 5 0 0 1-5 5h-3"/>'
            '<rect x="3" y="11" width="4" height="6" rx="2"/>'
            '<rect x="17" y="11" width="4" height="6" rx="2"/><path d="M11 20h2"/>',
    "order": '<rect x="4" y="3" width="16" height="18" rx="3"/>'
             '<path d="M8 8h8M8 12h8M8 16h4"/>',
    "shield": '<path d="M12 2 4 5v6c0 5 3 8 8 11 5-3 8-6 8-11V5Z"/><path d="m9 12 2 2 4-5"/>',
    "check": '<circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/>',
    "help": '<circle cx="12" cy="12" r="9"/><path d="M9.5 9a2.5 2.5 0 1 1 4 2c-1 .8-1.5 1-1.5 2.3m0 3h.01"/>',
}


def illustration(svg: str, name: str) -> str:
    data = b64encode(svg.encode()).decode()
    return f'<img alt="" class="{name}" src="data:image/svg+xml;base64,{data}">'


def icon(name: str) -> str:
    color = "white" if name == "bag" else "#007e6a"
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        f'stroke="{color}" '
        'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
        + ICONS[name] + "</svg>"
    )
    return illustration(svg, "glyph")


def money(cents: int) -> str:
    return f"¥{cents // 100:,}.{cents % 100:02d}"


@dataclass
class Page:
    account: RefundSession | None = None
    history: list[tuple[str, str]] = field(default_factory=list)
    review: Review | None = None
    ticket: Ticket | None = None
    expires: float = 0
    feedback: str = ""
    resume: bool = False
    pending: str = ""

    def accept(self, turn: Turn, text: str = "") -> None:
        self.feedback = ""
        self.review = turn.review
        self.ticket = turn.ticket
        self.resume = turn.stage == "confirming" and not turn.review
        if text:
            self.history.append(("buyer", text))
        if turn.review:
            self.expires = time.monotonic() + turn.review.expires_in
            if turn.review.action == "recover":
                answer = "提交结果暂时未知，请按原申请编号查询结果。"
            elif turn.recovery == "REVIEW_REQUIRED":
                answer = "暂未查到工单，请重新核对明细并授权。"
            else:
                intro = "申请已更新" if turn.review.changes else "已为你核算退款金额"
                answer = (
                    f"{intro}。{turn.review.product} × {turn.review.quantity} 件，"
                    f"预计退款 {money(turn.review.amount_cents)}。\n"
                    "请核对退款明细。如需修改，直接告诉我新的商品、数量或原因。"
                )
        elif turn.ticket and not text:
            answer = f"退款申请已提交。工单号 {turn.ticket.id}，{STATUS.get(turn.ticket.status, '请查询进度')}。"
        else:
            answer = turn.reply.replace("**", "").replace("`", "").replace("；", "。")
        self.history.append(("assistant", answer))


def reset(account: RefundSession | None = None, message: str = "") -> None:
    st.session_state.page = Page(account=account, feedback=message)
    st.rerun()


def perform(page: Page, text: str = "", *, transaction_key: str = "") -> None:
    try:
        if not page.account:
            RefundSession.check_message(text)
            page.pending = text
            page.feedback = "请先登录。登录后将发送这条消息。"
            st.rerun()
        if text:
            with st.spinner("正在处理你的问题…"):
                turn = page.account.message(text)
        elif page.review:
            if time.monotonic() >= page.expires:
                raise PortalError("核对时间已过，请重新核对申请。", invalidate=True)
            with st.spinner("正在核实申请…"):
                turn = page.account.confirm(page.review, transaction_key)
        else:
            return
        page.accept(turn, text)
    except PortalError as error:
        if error.logout:
            reset(message=str(error))
        page.feedback = str(error)
        if error.invalidate:
            page.resume = bool(page.review) or page.resume
            page.review = None
    st.rerun()


def heading(name: str, title: str, badge: str = "") -> None:
    extra = f'<span class="tag">{escape(badge)}</span>' if badge else ""
    st.html(f'<h2 class="section-title">{icon(name)}{title}{extra}</h2>')


def header(page: Page) -> None:
    with st.container(key="navigation", horizontal=True, vertical_alignment="center"):
        st.html(
            f'<div class="brand"><span>{icon("bag")}</span>售后服务中心</div>',
            width="stretch",
        )
        if page.account:
            st.html(f'<span class="user">{escape(page.account.profile.user_id)}</span>', width="content")
            if st.button("退出登录", key="logout", type="tertiary"):
                reset()
        else:
            st.html(f'<span class="safe">{icon("shield")}交易授权保护</span>', width="content")

    step = 3 if page.ticket else 2 if page.review else 1
    steps = "".join(
        f'<li class="{"active" if i == step else "done" if i < step else ""}">'
        f'<b>{"✓" if i < step else i}</b>{label}</li>'
        for i, label in enumerate(("填写申请", "核对明细", "提交结果"), 1)
    )
    title = ("申请退款", "核对退款申请", "退款申请已提交")[step - 1]
    if page.review and page.review.action == "recover":
        title = "查询提交结果"
    artwork = illustration((ASSETS / "parcel.svg").read_text(encoding="utf-8"), "parcel")
    st.html(
        f'<div class="hero"><div><h1>{title}</h1><ol>{steps}</ol></div>{artwork}</div>'
    )


def login(page: Page) -> None:
    with st.container(key="access", border=True):
        heading("order", "我的订单")
        st.html('<p class="lead">登录后可选择订单，查看可退金额和退款进度。</p>')
        with st.form("login", clear_on_submit=True, border=False):
            key = st.text_input("账号访问密钥", type="password", placeholder="请输入账号访问密钥",
                                autocomplete="off", key="access_key", label_visibility="collapsed")
            if st.form_submit_button("登录并查看订单", type="primary", width="stretch"):
                try:
                    with st.spinner("正在加载订单…"):
                        page.account = RefundSession.login(key.strip())
                except PortalError as error:
                    page.feedback = str(error)
                else:
                    page.feedback = ""
                    pending, page.pending = page.pending, ""
                    if pending:
                        perform(page, pending)
                    st.rerun()
        if page.feedback:
            st.warning(page.feedback)
        if page.pending:
            st.text(page.pending)
            if st.button("取消发送", type="tertiary"):
                page.pending = page.feedback = ""
                st.rerun()
    with st.container(key="faq", border=True):
        heading("help", "常见问题")
        with st.expander("找不到订单号，怎样申请退款？"):
            st.write("登录后选择对应订单，或直接告诉助手商品名称。若有多笔匹配的订单，按提示选择即可。")
        with st.expander("两种密钥分别用在哪里？"):
            st.write("登录时使用账号访问密钥。核对申请后，在授权栏输入买家交易密钥。两种密钥由服务管理员分别配置。")
        with st.expander("提交申请后，多久能收到退款？"):
            st.write("申请通过审核后进入退款流程。可在退款助手中查询进度，实际到账时间以支付渠道的处理结果为准。")


def orders(page: Page) -> None:
    with st.container(key="orders", border=True):
        items = page.account.profile.orders
        heading("order", "我的订单", f"{len(items)} 笔")
        st.html('<p class="lead">选择一笔订单，或在对话中输入订单号。</p>')
        if not items:
            st.info("当前账号暂无订单。")
        for item in items:
            with st.container(key=f"order_{item.order}"):
                st.html(f'<div class="order-num">{escape(item.order)}</div>'
                        f'<div class="products">{escape("、".join(item.products))}</div>')
                with st.container(horizontal=True, gap="small"):
                    if st.button("申请退款", key=f"apply_{item.order}"):
                        perform(page, f"订单 {item.order} 申请退款")
                    if st.button("查询进度", key=f"status_{item.order}", type="tertiary"):
                        perform(page, f"查询 {item.order} 的退款进度")


def details(item: Review | Ticket) -> None:
    is_review = isinstance(item, Review)
    fields = [
        ("订单号", item.order), ("退款商品", item.product),
        ("申请数量", f"{item.quantity} 件"), ("退款原因", item.reason),
    ]
    if is_review:
        fields.append(("商品编号", item.item))
        fields.append(("申请编号", item.authorization.requestId))
    else:
        fields.append(("工单号", item.id))
    lines = "".join(f"<div><dt>{label}</dt><dd>{escape(value)}</dd></div>" for label, value in fields)
    st.html(
        f'<div class="amount">{"预计退款" if is_review else "核定退款金额"}'
        f'<strong>{money(item.amount_cents)}</strong></div><dl class="receipt">{lines}</dl>'
    )


def review_panel(page: Page, review: Review) -> None:
    recover = review.action == "recover"
    with st.container(key="review", border=True):
        heading("order", "退款明细", "待查询" if recover else "待确认")
        details(review)
        if review.changes:
            names = {"order": "订单号", "item": "商品编号", "quantity": "数量",
                     "reason": "退款原因", "amount_cents": "预计退款"}
            previous = []
            for name, change in review.changes.items():
                if name in names:
                    old = change["from"]
                    value = money(old) if name == "amount_cents" else str(old)
                    previous.append(f'{names[name]} {value}{" 件" if name == "quantity" else ""}')
            if previous:
                st.caption("修改前的申请为" + "，".join(previous) + "。")
        if page.feedback:
            st.warning(page.feedback)
        if recover:
            if st.button("查询原申请结果", type="primary", width="stretch"):
                perform(page)
            return
        if review.manual_review:
            st.info("这笔申请预计需要人工审核。")
        with st.form(f"authorization_{len(page.history)}", clear_on_submit=True, border=False,
                     enter_to_submit=False):
            key = st.text_input("买家交易密钥", type="password", autocomplete="off",
                                placeholder="请输入独立的交易密钥")
            if st.form_submit_button("确认提交退款申请", type="primary", width="stretch"):
                perform(page, transaction_key=key.strip())
        if st.button("取消申请", type="tertiary", width="stretch"):
            perform(page, "取消申请")


def ticket_panel(page: Page, ticket: Ticket) -> None:
    with st.container(key="ticket", border=True):
        heading("check", "申请已提交")
        status = STATUS.get(ticket.status, "请查询退款进度")
        st.html(f'<div class="status">提交时状态 · {status}</div>')
        details(ticket)
        if st.button("查询最新进度", type="primary", width="stretch"):
            perform(page, f"查询 {ticket.order} 的退款进度")


def conversation(page: Page) -> None:
    recovering = page.review and page.review.action == "recover"
    with st.container(key="chat", border=True):
        with st.container(horizontal=True, vertical_alignment="center", key="chat_header"):
            heading("chat", "退款助手")
            if page.history and not recovering:
                if st.button("新建申请", icon=":material/add:", type="tertiary", key="new"):
                    reset(page.account.new_application())
        with st.container(key="transcript", height=263, border=False, autoscroll=True):
            if not page.history:
                st.html(
                    '<div class="welcome"><h3>你好，想办理哪笔退款？</h3>'
                    '<p>告诉我订单号、商品、数量和退款原因，我会帮你核算退款金额。</p>'
                    '<div class="sample"><span>可以这样说</span>'
                    '订单 ORD-20261201-001 的杯刷退 1 件，商家寄错了。</div></div>'
                )
            for role, content in page.history:
                st.html(f'<div class="bubble {role}">{escape(content)}</div>')
        if page.feedback and page.account and not page.review:
            st.warning(page.feedback)
        if not recovering:
            with st.container(horizontal=True, key="shortcuts", gap="small"):
                if page.resume and st.button("重新核对申请", key="resume", type="primary"):
                    perform(page, "继续申请")
                if page.review:
                    if st.button("修改申请", icon=":material/edit:"):
                        perform(page, "修改申请")
                else:
                    if st.button("查询进度", icon=":material/history:", key="history"):
                        perform(page, "查询退款进度")
                    if st.button("可退金额", icon=":material/account_balance_wallet:", key="balance"):
                        perform(page, "查询可退金额")
                if st.button("退款规则", icon=":material/description:", key="policy"):
                    perform(page, "退款规则是什么？")
            text = st.chat_input(
                "输入修改内容，例如改成 2 件" if page.review else "输入订单号或描述退款需求…",
                key="message", max_chars=1024,
            )
            if text and text.strip():
                perform(page, text.strip())
        st.html(f'<div class="privacy">{icon("shield")}请勿在对话中发送密码或密钥</div>')


def main() -> None:
    st.set_page_config(page_title="退款申请 · 售后服务中心", page_icon=":material/package_2:",
                       layout="wide", initial_sidebar_state="collapsed")
    st.html(ASSETS / "refund.css")
    if "page" not in st.session_state:
        st.session_state.page = Page()
    page = st.session_state.page
    header(page)
    with st.container(key="workspace"):
        conversation(page)
        if not page.account:
            login(page)
        elif page.review:
            review_panel(page, page.review)
        elif page.ticket:
            ticket_panel(page, page.ticket)
        else:
            orders(page)


if __name__ == "__main__":
    main()
