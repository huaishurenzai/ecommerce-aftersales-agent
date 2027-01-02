"""通过 HTTP 核对售后服务的默认配置和模拟订单报价。"""

import os
from uuid import uuid4

import pytest

from client import AgentClient


@pytest.mark.docker
def test_aftersales_quote():
    client = AgentClient(os.getenv("AGENT_URL", "http://127.0.0.1:8080"))
    assert client.agent == "aftersales-agent"
    assert [agent.key for agent in client.info.agents] == ["aftersales-agent"]
    response = client.invoke(
        "ORD-20261201-001 杯刷退一件，寄错了",
        thread_id=str(uuid4()),
        user_id="U-1001",
        agent_config={"use_mock_tools": True, "disable_llm_extraction": True},
    )
    assert response.type == "ai"
    assert "杯刷" in response.content
    assert "15.00" in response.content
    assert "确认" in response.content
