"""Distributed refund API. Only a reviewed checkpoint may authorize a write."""
import json
import logging
import os
import re
import secrets
import time
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import HumanMessage
from refund_checkpoint import RedisSaver
from pydantic import BaseModel, ConfigDict, Field

from agents.aftersales_agent.aftersales_agent import (
    REASON_LABELS, _parse_confirmation_intent, build_aftersales_graph,
)
from agents.aftersales_agent.execution import NODE, PERMISSIONS, TurnBudget
from agents.aftersales_agent.mcp_client import fetch_user_orders
from mcp_server.mcp_client import AftersalesMcpClient, classify_tool_outcome

logger = logging.getLogger("uvicorn.error")
bearer = HTTPBearer(auto_error=False)
FIELDS = ("request_id", "user_id", "order_id", "order_item_id", "quantity", "reason_code")
READ = {"list_user_orders", "get_order_detail", "get_order_refund_history", "get_refund_diagnosis"}


class Usage(BaseCallbackHandler):
    def __init__(self):
        self.tokens = 0
        self.calls = 0
        self.errors = 0

    def on_llm_error(self, error, **kwargs):
        self.errors += 1

    def on_llm_end(self, response, **kwargs):
        self.calls += 1
        metadata = response.llm_output or {}
        usage = metadata.get("token_usage") or {}
        self.tokens += usage.get("total_tokens") or sum(
            (getattr(group[0].message, "usage_metadata", None) or {}).get("total_tokens", 0)
            for group in response.generations if group and hasattr(group[0], "message")
        )


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    text: str = Field(min_length=1, max_length=1024)


class Confirm(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approval: str | None = Field(default=None, pattern=r"^[0-9a-f-]{36}$")
    review_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class ScopedTools:
    def __init__(self, backend, user, trace, approved=None, approval=None, budget=None):
        self.budget = budget
        self.approval = approval
        self.backend, self.user, self.trace, self.approved = backend, user, trace, approved
        self.events = []

    async def call_tool(self, name, arguments):
        start = time.perf_counter()
        outcome = "denied"
        try:
            allowed = (name == "get_partial_refund_rules" and (not arguments.get("quote") or
                       arguments["quote"].get("userId") == self.user)) or (
                name in READ and arguments.get("user_id") == self.user)
            if self.approved and self.approved["user_id"] == self.user:
                if name == "create_aftersales_ticket":
                    allowed = all(arguments.get(k) == self.approved[k] for k in FIELDS)
                if name == "get_ticket_by_request_id":
                    allowed = arguments.get("request_id") == self.approved["request_id"]
            if self.budget and name not in PERMISSIONS.get(NODE.get(), set()):
                allowed = False
            if not allowed:
                raise HTTPException(403, "操作与已核对的申请不符")
            outcome = "error"
            if name == "create_aftersales_ticket" and self.approval:
                arguments = dict(arguments, approval=self.approval, **self.approved["binding"])
            args = dict(arguments, trace_id=self.trace)
            try:
                if self.budget:
                    result = await self.budget.call("tool", self.backend.call_tool, name, args)
                else:
                    result = await self.backend.call_tool(name, args)
            except TimeoutError:
                result = {"status": "timeout", "errorCode": "TOOL_TIMEOUT", "message": "调用超时"}
            outcome = classify_tool_outcome(result)
            return result
        finally:
            self.events.append(dict(node=NODE.get(), tool=name, outcome=outcome, ms=round((time.perf_counter()-start)*1000)))


def create_app(*, backend=None, database=None, accounts=None, clock=time.time, ttl=300):


    @asynccontextmanager
    async def lifespan(app):
        keys = accounts if accounts is not None else json.loads(os.environ["REFUND_ACCOUNTS"])
        if (not isinstance(keys, dict) or not keys
                or any(not re.fullmatch(r"U-[0-9]+", user) or not isinstance(key, str)
                       or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", key) for user, key in keys.items())
                or len(set(keys.values())) != len(keys)):
            raise RuntimeError("退款账号或访问密钥配置无效")
        app.state.keys = keys
        client = backend or AftersalesMcpClient()
        try:
            if backend is None:
                await client.warmup()
                required = READ | {"get_partial_refund_rules", "get_ticket_by_request_id", "create_aftersales_ticket"}
                if not required.issubset(await client.list_tool_names()):
                    raise RuntimeError("退款服务缺少必要的 MCP 工具")
            async with RedisSaver.from_conn_string(database) as saver:
                await saver.setup()
                app.state.saver = saver
                app.state.graph = build_aftersales_graph().compile(checkpointer=saver)
                app.state.client = client
                yield
        finally:
            if backend is None:
                client.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return JSONResponse({"detail": "请检查会话编号和请求字段"}, status_code=422)

    @app.middleware("http")
    async def trace(request: Request, call_next):
        start = time.perf_counter()
        record = {"trace_id": "trc-" + uuid4().hex, "status": 500}
        request.state.record = record
        try:
            response = await call_next(request)
            response.headers["X-Trace-Id"] = record["trace_id"]
            response.headers["Cache-Control"] = "no-store"
            record["status"] = response.status_code
            return response
        finally:
            record["ms"] = round((time.perf_counter()-start)*1000)
            logger.info("refund_event %s", json.dumps(record))

    def identity(request: Request, auth: HTTPAuthorizationCredentials | None = Depends(bearer)):
        if auth and auth.credentials.isascii():
            for user, key in request.app.state.keys.items():
                if secrets.compare_digest(auth.credentials, key):
                    return user
        raise HTTPException(401, "请提供有效凭据", headers={"WWW-Authenticate": "Bearer"})

    @app.get("/ready", status_code=204)
    async def ready():
        return Response(status_code=204)

    @app.get("/orders")
    async def orders(request: Request, user=Depends(identity)):
        record = request.state.record
        record["operation"] = "orders"
        tools = ScopedTools(request.app.state.client, user, record["trace_id"])
        record["tools"] = tools.events
        result = await fetch_user_orders(
            user, trace_id=record["trace_id"], config={"configurable": {"mcp_client": tools}}
        )
        if not result["ok"]:
            raise HTTPException(503, "暂时无法获取订单，请稍后重试")
        return {"user_id": user, "orders": [
            {"order": row["orderId"], "products": row["productNames"]}
            for row in result["orders"] if row.get("userId", user) == user
        ]}

    async def execute(request, user, session, payload):
        graph = request.app.state.graph
        thread = f"{user}:{session}"
        record = request.state.record
        confirming = isinstance(payload, Confirm)
        record["operation"] = "confirm" if confirming else "message"
        saver = request.app.state.saver
        client = saver.client
        key = saver.prefix + ":review:" + thread
        lock = client.lock(key + ":busy", timeout=180, blocking=False)
        if not await lock.acquire():
            record["decision"] = "busy"
            raise HTTPException(409, "会话正在处理其他请求")
        try:
            opts = {"thread_id": thread, "user_id": user, "trace_id": record["trace_id"]}
            if os.getenv("REFUND_MODEL"):
                opts["model"] = os.environ["REFUND_MODEL"]
            budget = TurnBudget()
            opts["turn_budget"] = budget
            record["execution"] = budget.events
            usage = Usage()
            config = {"configurable": opts, "callbacks": [usage]}
            before = await graph.aget_state(config)
            state = before.values
            record["before"] = state.get("stage", "new")
            now = clock()
            approved = None
            if confirming:
                review = json.loads(await client.get(key) or "null")
                if (not review or review[0] <= now or not secrets.compare_digest(review[1], payload.review_id)
                        or review[2] != before.config["configurable"].get("checkpoint_id")
                        or before.next or state.get("paused") or state.get("user_id") != user
                        or state.get("stage") not in ("confirming", "submit_uncertain")):
                    record["decision"] = "stale"
                    raise HTTPException(409, "确认已失效，请重新核对申请")
                if backend is None and not payload.approval and state.get("stage") == "confirming":
                    raise HTTPException(403, "请先通过交易服务授权该申请")
                if state.get("stage") == "submit_uncertain" and not payload.approval:
                    opts["lookup_only"] = True
                approved = {k: state[k] for k in FIELDS}
                approved["binding"] = dict(session_id=str(session), checkpoint_id=review[2],
                                           amount_cents=review[3])
                text = "确认"
            else:
                text = payload.text
                if _parse_confirmation_intent(text) is True:
                    record["decision"] = "separate_confirmation_required"
                    raise HTTPException(
                        409, "请核对退款明细，使用确认按钮提交申请",
                        headers={"X-Refund-Decision": record["decision"]},
                    )
            if not confirming:
                await client.delete("refund:current:" + thread)
            await client.delete(key)
            tools = ScopedTools(request.app.state.client, user, record["trace_id"], approved,
                                payload.approval if confirming else None, budget)
            record["tools"] = tools.events
            opts["mcp_client"] = tools
            record["decision"] = "authorized" if approved else "read_only"
            if not confirming and state.get("stage") == "submit_uncertain":
                result = state
            else:
                result = await graph.ainvoke({"messages": [HumanMessage(content=text)]}, config)
            stage = result.get("stage", "collecting")
            record["after"] = stage
            reply = result["messages"][-1].content
            output = dict(stage=stage, reply=reply, trace_id=record["trace_id"])
            if stage == "submitted" and (ticket := result.get("submitted_ticket")):
                output["ticket"] = dict(
                    id=ticket["ticketId"], order=ticket["orderId"], product=result["product_name"],
                    quantity=ticket["quantity"], amount_cents=ticket["refundAmountCents"],
                    reason=REASON_LABELS[result["reason_code"]], status=ticket["status"],
                )
            if (stage in ("confirming", "submit_uncertain") and not result.get("paused")
                    and not result.get("context_reply") and not result.get("last_inquiry")
                    and result.get("request_id")):
                saved = await graph.aget_state({"configurable": {"thread_id": thread}})
                if saved.next or any(result.get(k) != saved.values.get(k) for k in FIELDS):
                    raise HTTPException(409, "申请状态发生变化，请重新核对")
                token = secrets.token_hex(16)
                checkpoint = saved.config["configurable"]["checkpoint_id"]
                amount = result["quoted_amount_cents"]
                async with client.pipeline() as pipe:
                    pipe.set(key, json.dumps([clock()+ttl, token, checkpoint, amount]), ex=ttl)
                    pipe.set("refund:current:" + thread, checkpoint, ex=ttl)
                    await pipe.execute()
                output["review"] = dict(review_id=token, expires_in=ttl, order=result["order_id"],
                                        item=result["order_item_id"], product=result["product_name"],
                                        quantity=result["quantity"], reason=REASON_LABELS[result["reason_code"]],
                                        amount_cents=result["quoted_amount_cents"],
                                        manual_review=result.get("manual_review"),
                                        action="recover" if stage == "submit_uncertain" else "submit")
                card = output["review"]
                card["authorization"] = dict(sessionId=str(session), checkpointId=checkpoint,
                                             requestId=result["request_id"], orderId=card["order"],
                                             orderItemId=card["item"], quantity=card["quantity"],
                                             reasonCode=result["reason_code"], amountCents=card["amount_cents"])
                if state.get("stage") == "confirming" and state.get("request_id"):
                    previous = dict(order=state["order_id"], item=state["order_item_id"],
                                    quantity=state["quantity"], reason=REASON_LABELS[state["reason_code"]],
                                    amount_cents=state["quoted_amount_cents"])
                    card["changes"] = {k: {"from": v, "to": card[k]} for k, v in previous.items()
                                       if card[k] != v}
                    record["changed_fields"] = list(card["changes"])
                output["reply"] = reply.replace("回复 **“确认”**", "使用当前核对页的确认按钮")
            if result.get("last_inquiry"):
                if "citations" in result["last_inquiry"]:
                    output["citations"] = result["last_inquiry"]["citations"]
                    record["clause_ids"] = [ref["id"] for ref in output["citations"]]
                    record["policy_mode"] = result["last_inquiry"]["policy_mode"]
                if report := result["last_inquiry"].get("diagnosis"):
                    output["diagnosis"] = report
                    record["findings"] = [row["code"] for row in report]
                record["intents"] = result["last_inquiry"]["intents"]
                record["source"] = result["last_inquiry"]["source"]
            if result.get("recovery_action"):
                record["recovery"] = output["recovery"] = result["recovery_action"]
            record["usage"] = output["usage"] = dict(calls=usage.calls, tokens=usage.tokens, errors=usage.errors)
            return output
        finally:
            await lock.release()

    @app.post("/sessions/{session}/messages")
    async def message(session: UUID, payload: Message, request: Request, user=Depends(identity)):
        return await execute(request, user, session, payload)

    @app.post("/sessions/{session}/confirm")
    async def confirm(session: UUID, payload: Confirm, request: Request, user=Depends(identity)):
        return await execute(request, user, session, payload)

    return app
