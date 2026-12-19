"""Exercise FastAPI authorization, JSON and SSE across one after-sales thread."""
import asyncio
import importlib
import json
import secrets
from unittest.mock import patch
from uuid import uuid4

import httpx
from pydantic import SecretStr
from runner import build_aftersales_graph, MemorySaver, SandboxBackend

service = importlib.import_module("service.service")
client_module = importlib.import_module("agents.aftersales_agent.mcp_client")


async def main():
    secret = secrets.token_urlsafe()
    graph = build_aftersales_graph().compile(checkpointer=MemorySaver())
    backend = SandboxBackend()
    base = "/aftersales-agent"
    payload = dict(thread_id=str(uuid4()), user_id="U-1001",
                   agent_config={"disable_llm_extraction": True},
                   message="ORD-20261201-001 杯刷退一件，质量问题")
    assert service.get_agent("aftersales-agent") is not None
    with (patch.object(service.settings, "AUTH_SECRET", SecretStr(secret)),
          patch.object(service.settings, "LANGFUSE_TRACING", False),
          patch.object(service, "get_agent", return_value=graph),
          patch.object(client_module, "_resolve_mcp_client", return_value=backend)):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=service.app),
                                      base_url="http://test") as client:
            for route in ("/invoke", "/stream"):
                assert (await client.post(base + route, json=payload)).status_code == 401
            assert not backend.tool_trace
            client.headers["Authorization"] = "Bearer " + secret
            response = await client.post(base + "/invoke", json=payload)
            assert response.status_code == 200, response.text
            assert "人工审核" in response.json()["content"]
            for question, marker in [("ORD-20261202-002 还能退多少", "¥80.00"),
                                     ("继续申请", "杯刷"), ("确认", "待人工审核")]:
                payload["message"] = question
                async with client.stream("POST", base + "/stream", json=payload) as stream:
                    assert stream.headers["content-type"].startswith("text/event-stream")
                    frames = [line[6:] async for line in stream.aiter_lines() if line.startswith("data: ")]
                assert frames[-1] == "[DONE]"
                events = [json.loads(line) for line in frames[:-1]]
                assert [r["type"] for r in events] == ["message"], events
                assert marker in events[0]["content"]["content"], events
            assert len(backend.get_snapshot("ORD-20261201-001")["new_tickets"]) == 1
            assert not backend.get_snapshot("ORD-20261202-002")["new_tickets"]
    print("PASS FastAPI 401, JSON, SSE, cross-order inquiry, resume and submission")


if __name__ == "__main__":
    asyncio.run(main())
