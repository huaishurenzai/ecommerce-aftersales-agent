"""第 8~9 天：售后 MCP Client（支持常驻 stdio 长会话复用）与工具结果分类器。

性能优化重点：
- 若每次 call_tool() 都临时拉起并销毁 Python MCP Server 子进程，在 Windows 下每次
  CreateProcess + Python 解释器初始化 + 依赖导入 + MCP initialize 握手约耗时 5~6 秒；
  一轮对话若连续调用 2 个工具就会卡顿 10~12 秒。
- 本客户端通过后台独立事件循环线程（Windows 下固定使用支持子进程的 ProactorEventLoop）
  维护**常驻 MCP stdio 会话（Session Pooling / Reuse）**：首次调用完成子进程启动与握手后，
  后续工具调用直接走已就绪的内存管道复用 JSON-RPC 会话，单次工具调用耗时从 ~6000ms 降至 ~10ms。
"""

from __future__ import annotations

import asyncio
import atexit
import json
import logging
import os
import sys
import threading
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, TypeVar

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

logger = logging.getLogger(__name__)

_DEFAULT_SERVER_SCRIPT = Path(__file__).resolve().parent / "aftersales_mcp_server.py"
_T = TypeVar("_T")


def _extract_json_from_mcp_result(result: Any) -> dict[str, Any]:
    """从 MCP CallToolResult 中提取结构化 JSON 字典。"""
    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict):
        if "ok" in structured and "status" in structured:
            return structured
        inner = structured.get("result")
        if isinstance(inner, dict):
            return inner

    content_blocks = getattr(result, "content", None) or []
    for block in content_blocks:
        text = getattr(block, "text", None)
        if isinstance(text, str) and text.strip():
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                return {
                    "ok": False,
                    "status": "transport_error",
                    "httpStatus": None,
                    "errorCode": "INVALID_MCP_PAYLOAD",
                    "message": text,
                    "traceId": None,
                    "data": None,
                    "details": None,
                }

    return {
        "ok": False,
        "status": "transport_error",
        "httpStatus": None,
        "errorCode": "EMPTY_MCP_RESPONSE",
        "message": "MCP 工具未返回有效内容",
        "traceId": None,
        "data": None,
        "details": None,
    }


def classify_tool_outcome(result: dict[str, Any]) -> str:
    """将 MCP 工具返回的统一信封归类为 Agent 决策标签。"""
    if result.get("ok") is True and result.get("status") == "ok":
        return "OK"

    status = result.get("status")
    error_code = result.get("errorCode")

    if status == "timeout" or error_code == "TOOL_TIMEOUT":
        return "TOOL_TIMEOUT"
    if error_code == "INSUFFICIENT_REFUND_QUOTA":
        return "INSUFFICIENT_QUOTA"
    if error_code == "TICKET_NOT_FOUND":
        return "TICKET_NOT_FOUND"
    if error_code == "ORDER_NOT_FOUND":
        return "ORDER_NOT_FOUND"
    if error_code == "ORDER_OWNERSHIP_MISMATCH":
        return "OWNERSHIP_MISMATCH"
    if status in ("business_error", "not_found"):
        return "BUSINESS_REJECTED"
    return "BACKEND_UNAVAILABLE"


class _PersistentMcpWorker:
    """在独立后台守护线程中维护单一常驻 MCP stdio 子进程与已握手 ClientSession。"""

    def __init__(
        self,
        params_factory: Callable[[], StdioServerParameters],
        errlog: Any = None,
    ) -> None:
        self._params_factory = params_factory
        self._errlog = errlog
        self._thread_lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._call_lock: asyncio.Lock | None = None
        self._owner_task: asyncio.Task[None] | None = None
        self._stop_event: asyncio.Event | None = None
        self._mcp_session: ClientSession | None = None
        self._closed = False
        atexit.register(self.close)

    def _ensure_thread_started(self) -> asyncio.AbstractEventLoop:
        with self._thread_lock:
            if self._loop is not None and not self._loop.is_closed():
                return self._loop

            ready = threading.Event()

            def _thread_main() -> None:
                if sys.platform == "win32":
                    loop: asyncio.AbstractEventLoop = asyncio.ProactorEventLoop()  # type: ignore[attr-defined]
                else:
                    loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                self._loop = loop
                self._call_lock = asyncio.Lock()
                ready.set()
                try:
                    loop.run_forever()
                finally:
                    loop.close()

            self._closed = False
            self._thread = threading.Thread(
                target=_thread_main,
                name="aftersales-mcp-stdio-worker",
                daemon=True,
            )
            self._thread.start()
            ready.wait(timeout=5.0)
            assert self._loop is not None
            return self._loop

    async def _ensure_session_on_worker_loop(self) -> ClientSession:
        if self._mcp_session is not None and self._owner_task is not None and not self._owner_task.done():
            return self._mcp_session

        await self._teardown_session_on_worker_loop()

        ready_fut: asyncio.Future[ClientSession] = asyncio.get_running_loop().create_future()
        stop_evt = asyncio.Event()
        self._stop_event = stop_evt

        async def _session_owner() -> None:
            try:
                params = self._params_factory()
                stdio_kwargs = {"errlog": self._errlog} if self._errlog is not None else {}
                async with stdio_client(params, **stdio_kwargs) as (read_stream, write_stream):
                    async with ClientSession(read_stream, write_stream) as mcp_session:
                        await mcp_session.initialize()
                        self._mcp_session = mcp_session
                        if not ready_fut.done():
                            ready_fut.set_result(mcp_session)
                        await stop_evt.wait()
            except BaseException as exc:  # noqa: BLE001
                if not ready_fut.done():
                    ready_fut.set_exception(exc)
            finally:
                self._mcp_session = None

        self._owner_task = asyncio.create_task(_session_owner())
        return await ready_fut

    async def _teardown_session_on_worker_loop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        if self._owner_task is not None:
            try:
                await asyncio.wait_for(self._owner_task, timeout=2.0)
            except BaseException:  # noqa: BLE001
                self._owner_task.cancel()
        self._owner_task = None
        self._stop_event = None
        self._mcp_session = None

    async def _run_with_session(
        self,
        op: Callable[[ClientSession], Awaitable[_T]],
    ) -> _T:
        assert self._call_lock is not None
        async with self._call_lock:
            session = await self._ensure_session_on_worker_loop()
            try:
                return await op(session)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Persistent MCP session broken (%s), reconnecting once...", exc)
                await self._teardown_session_on_worker_loop()
                session = await self._ensure_session_on_worker_loop()
                return await op(session)

    async def execute(self, op: Callable[[ClientSession], Awaitable[_T]]) -> _T:
        loop = self._ensure_thread_started()
        conc_fut = asyncio.run_coroutine_threadsafe(self._run_with_session(op), loop)
        return await asyncio.wrap_future(conc_fut)

    def close(self) -> None:
        with self._thread_lock:
            if self._closed or self._loop is None or self._loop.is_closed():
                return
            self._closed = True
            loop = self._loop
            try:
                fut = asyncio.run_coroutine_threadsafe(self._teardown_session_on_worker_loop(), loop)
                fut.result(timeout=2.0)
            except BaseException:  # noqa: BLE001
                pass
            try:
                loop.call_soon_threadsafe(loop.stop)
            except RuntimeError:
                pass


class AftersalesMcpClient:
    """基于官方 MCP SDK（stdio）的售后工具客户端（默认开启常驻长会话复用）。"""

    def __init__(
        self,
        *,
        java_base_url: str | None = None,
        timeout_seconds: float | None = None,
        server_script: Path | None = None,
        keep_alive: bool = True,
        errlog: Any = None,
    ) -> None:
        self.java_base_url = java_base_url
        self.timeout_seconds = timeout_seconds
        self.server_script = server_script or _DEFAULT_SERVER_SCRIPT
        self.keep_alive = keep_alive
        self.errlog = errlog
        self._worker: _PersistentMcpWorker | None = (
            _PersistentMcpWorker(self._build_server_params, errlog=errlog) if keep_alive else None
        )

    def _build_server_params(self) -> StdioServerParameters:
        env = os.environ.copy()
        env.pop("REFUND_ACCOUNTS", None)
        if self.java_base_url is not None:
            env["AFTERSALES_JAVA_BASE_URL"] = self.java_base_url
        if self.timeout_seconds is not None:
            env["AFTERSALES_HTTP_TIMEOUT_SECONDS"] = str(self.timeout_seconds)
        return StdioServerParameters(
            command=sys.executable,
            args=[str(self.server_script)],
            env=env,
        )

    @asynccontextmanager
    async def session(self) -> AsyncIterator[ClientSession]:
        """一次性独立会话上下文管理器（兼容单次手动会话管理）。"""
        params = self._build_server_params()
        stdio_kwargs = {"errlog": self.errlog} if self.errlog is not None else {}
        async with stdio_client(params, **stdio_kwargs) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as mcp_session:
                await mcp_session.initialize()
                yield mcp_session

    async def warmup(self) -> None:
        """预热常驻 MCP Server 子进程与初始化握手，使首轮用户请求零冷启动等待。"""
        if self._worker is not None:
            await self._worker.execute(lambda s: s.list_tools())

    def close(self) -> None:
        if self._worker is not None:
            self._worker.close()

    async def list_tool_names(self) -> list[str]:
        if self._worker is not None:
            resp = await self._worker.execute(lambda s: s.list_tools())
            return [t.name for t in resp.tools]
        async with self.session() as mcp_session:
            resp = await mcp_session.list_tools()
            return [t.name for t in resp.tools]

    async def call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        args = arguments or {}
        if self._worker is not None:
            raw_result = await self._worker.execute(lambda s: s.call_tool(tool_name, args))
            return _extract_json_from_mcp_result(raw_result)
        async with self.session() as mcp_session:
            raw_result = await mcp_session.call_tool(tool_name, args)
            return _extract_json_from_mcp_result(raw_result)
