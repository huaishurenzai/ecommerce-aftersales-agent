"""Single-worker refund API. Only a reviewed checkpoint may authorize a write."""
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
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from pydantic import BaseModel, ConfigDict, Field

from agents.aftersales_agent.aftersales_agent import (
    REASON_LABELS, _parse_confirmation_intent, build_aftersales_graph,
)
from mcp_server.mcp_client import AftersalesMcpClient, classify_tool_outcome

logger = logging.getLogger("uvicorn.error")
bearer = HTTPBearer(auto_error=False)
FIELDS = ("request_id", "user_id", "order_id", "order_item_id", "quantity", "reason_code")
READ = {"list_user_orders", "get_order_detail", "get_order_refund_history", "get_refund_diagnosis"}


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    text: str = Field(min_length=1, max_length=1024)


class Confirm(BaseModel):
    model_config = ConfigDict(extra="forbid")
    review_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class ScopedTools:
    def __init__(self, backend, user, trace, approved=None):
        self.backend, self.user, self.trace, self.approved = backend, user, trace, approved
        self.events = []

    async def call_tool(self, name, arguments):
        start = time.perf_counter()
        outcome = "denied"
        try:
            allowed = name == "get_partial_refund_rules" or (
                name in READ and arguments.get("user_id") == self.user)
            if self.approved and self.approved["user_id"] == self.user:
                if name == "create_aftersales_ticket":
                    allowed = all(arguments.get(k) == self.approved[k] for k in FIELDS)
                if name == "get_ticket_by_request_id":
                    allowed = arguments.get("request_id") == self.approved["request_id"]
            if not allowed:
                raise HTTPException(403, "操作与已核对的申请不符")
            outcome = "error"
            result = await self.backend.call_tool(name, dict(arguments, trace_id=self.trace))
            outcome = classify_tool_outcome(result)
            return result
        finally:
            self.events.append(dict(tool=name, outcome=outcome, ms=round((time.perf_counter()-start)*1000)))


def create_app(*, backend=None, database=None, accounts=None, clock=time.monotonic, ttl=300):
    busy = set()
    reviews = {}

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
            async with AsyncSqliteSaver.from_conn_string(database or os.environ["SQLITE_DB_PATH"]) as saver:
                await saver.setup()
                app.state.graph = build_aftersales_graph().compile(checkpointer=saver)
                app.state.client = client
                yield
        finally:
            reviews.clear()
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

    async def execute(request, user, session, payload):
        graph = request.app.state.graph
        thread = f"{user}:{session}"
        record = request.state.record
        confirming = isinstance(payload, Confirm)
        record["operation"] = "confirm" if confirming else "message"
        if thread in busy:
            record["decision"] = "busy"
            raise HTTPException(409, "会话正在处理其他请求")
        busy.add(thread)
        try:
            opts = {"thread_id": thread, "user_id": user, "trace_id": record["trace_id"]}
            config = {"configurable": opts}
            before = await graph.aget_state(config)
            state = before.values
            record["before"] = state.get("stage", "new")
            now = clock()
            for key in [k for k, v in reviews.items() if v[0] <= now]:
                del reviews[key]
            approved = None
            if confirming:
                review = reviews.get(thread)
                if (not review or not secrets.compare_digest(review[1], payload.review_id)
                        or review[2] != before.config["configurable"].get("checkpoint_id")
                        or before.next or state.get("paused") or state.get("user_id") != user
                        or state.get("stage") not in ("confirming", "submit_uncertain")):
                    record["decision"] = "stale"
                    raise HTTPException(409, "确认已失效，请重新核对申请")
                approved = {k: state[k] for k in FIELDS}
                text = "确认"
            else:
                text = payload.text
                if _parse_confirmation_intent(text) is True:
                    record["decision"] = "separate_confirmation_required"
                    raise HTTPException(409, "请通过确认接口提交当前核对页的 review_id")
            reviews.pop(thread, None)
            tools = ScopedTools(request.app.state.client, user, record["trace_id"], approved)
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
            if (stage in ("confirming", "submit_uncertain") and not result.get("paused")
                    and not result.get("context_reply") and not result.get("last_inquiry")
                    and result.get("request_id")):
                saved = await graph.aget_state({"configurable": {"thread_id": thread}})
                if saved.next or any(result.get(k) != saved.values.get(k) for k in FIELDS):
                    raise HTTPException(409, "申请状态发生变化，请重新核对")
                token = secrets.token_hex(16)
                reviews[thread] = (clock()+ttl, token, saved.config["configurable"]["checkpoint_id"])
                output["review"] = dict(review_id=token, expires_in=ttl, order=result["order_id"],
                                        item=result["order_item_id"], product=result["product_name"],
                                        quantity=result["quantity"], reason=REASON_LABELS[result["reason_code"]],
                                        amount_cents=result["quantity"] * result["unit_price_cents"],
                                        action="recover" if stage == "submit_uncertain" else "submit")
                card = output["review"]
                if state.get("stage") == "confirming" and state.get("request_id"):
                    previous = dict(order=state["order_id"], item=state["order_item_id"],
                                    quantity=state["quantity"], reason=REASON_LABELS[state["reason_code"]],
                                    amount_cents=state["quantity"] * state["unit_price_cents"])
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
                record["recovery"] = result["recovery_action"]
            return output
        finally:
            busy.discard(thread)

    @app.post("/sessions/{session}/messages")
    async def message(session: UUID, payload: Message, request: Request, user=Depends(identity)):
        return await execute(request, user, session, payload)

    @app.post("/sessions/{session}/confirm")
    async def confirm(session: UUID, payload: Confirm, request: Request, user=Depends(identity)):
        return await execute(request, user, session, payload)

    return app
