import asyncio
from uuid import uuid4

from langgraph.checkpoint.base import empty_checkpoint
from refund_checkpoint import RedisSaver
from benchmark_rag import test_retrieval
from agents.aftersales_agent.inquiry import answer_policy


def test_history_and_writes():
    async def check():
        name = uuid4().hex
        config = {"configurable":{"thread_id":"alice"}}
        async with RedisSaver.from_conn_string(name) as first:
            parent = await first.aput(config,empty_checkpoint(),{"step":0},{})
            await first.aput_writes(parent,[("channel","first")],"task")
            await first.aput_writes(parent,[("channel","duplicate")],"task")
            latest = await first.aput(parent,empty_checkpoint(),{"step":1},{})
        async with RedisSaver.from_conn_string(name) as second:
            assert (await second.aget_tuple(config)).parent_config == parent
            rows = [item async for item in second.alist(config,before=latest,limit=1)]
            assert len(rows)==1 and rows[0].config==parent
            assert rows[0].pending_writes==[("task","channel","first")]
    asyncio.run(check())


def test_policy_topic_precedes_general_question():
    answer, refs, _ = asyncio.run(answer_policy("售后政策咨询，运费险赔付标准是什么",{},{}))
    assert "首重" in answer and refs[0]["id"]=="faq-06-01"
