import os
from uuid import uuid4

import pytest

from client import AgentClient

MOCK_CONFIG = {"use_mock_tools": True, "disable_llm_extraction": True}
THREAD_ID = os.environ.get("SMOKE_THREAD_ID", str(uuid4()))


@pytest.mark.docker
def test_checkpointer_persists_history():
    """Read back both buyer messages from one conversation."""
    client = AgentClient(os.getenv("AGENT_URL", "http://localhost:8080"))

    client.invoke("我想申请退款", thread_id=THREAD_ID, agent_config=MOCK_CONFIG)
    client.invoke("先取消申请", thread_id=THREAD_ID, agent_config=MOCK_CONFIG)

    history = client.get_history(thread_id=THREAD_ID)
    human_messages = [m for m in history.messages if m.type == "human"]
    assert len(human_messages) == 2
    assert human_messages[0].content == "我想申请退款"
    assert human_messages[1].content == "先取消申请"


@pytest.mark.docker
def test_threads_lists_user_threads():
    """List only the selected user’s conversations in reverse chronological order."""
    client = AgentClient(os.getenv("AGENT_URL", "http://localhost:8080"))
    user_id = f"{THREAD_ID}-user"
    other_user_id = f"{THREAD_ID}-other"

    single_turn = f"{THREAD_ID}-single"
    multi_turn = f"{THREAD_ID}-multi"
    client.invoke("申请退款", thread_id=single_turn, user_id=user_id, agent_config=MOCK_CONFIG)
    client.invoke("我想退货", thread_id=multi_turn, user_id=user_id, agent_config=MOCK_CONFIG)
    client.invoke("取消退款", thread_id=multi_turn, user_id=user_id, agent_config=MOCK_CONFIG)
    client.invoke("查询退款进度", thread_id=f"{THREAD_ID}-other", user_id=other_user_id, agent_config=MOCK_CONFIG)

    threads = client.get_user_threads(user_id=user_id).threads
    # Most recently updated first; the single-turn thread must be listed even though
    # it never advanced past its head checkpoint.
    assert [t.thread_id for t in threads] == [multi_turn, single_turn]
    assert [t.title for t in threads] == ["我想退货", "申请退款"]
    assert all(t.updated_at for t in threads)

    other_threads = client.get_user_threads(user_id=other_user_id).threads
    assert [t.thread_id for t in other_threads] == [f"{THREAD_ID}-other"]
