"""Redis storage for asynchronous LangGraph checkpoints and pending writes."""
import json
import hashlib
import os
from contextlib import asynccontextmanager

import redis.asyncio as redis
from langgraph.checkpoint.base import BaseCheckpointSaver, CheckpointTuple, WRITES_IDX_MAP, get_checkpoint_metadata


class RedisSaver(BaseCheckpointSaver):
    @classmethod
    @asynccontextmanager
    async def from_conn_string(cls, namespace=None):
        saver = cls()
        url = os.getenv("REFUND_REDIS_URL", "redis://127.0.0.1:6379")
        async with redis.from_url(url, socket_timeout=4) as client:
            saver.client = client
            saver.prefix = "graph:" + hashlib.sha256((namespace or "refund").encode()).hexdigest()
            yield saver

    async def setup(self):
        await self.client.ping()

    def key(self, config):
        c = config["configurable"]
        return self.prefix + ":{" + c["thread_id"] + "}:" + c.get("checkpoint_ns", "")

    def encode(self, value):
        tag, data = self.serde.dumps_typed(value)
        return tag.encode() + b":" + data

    def decode(self, raw):
        tag, data = raw.split(b":", 1)
        return self.serde.loads_typed((tag.decode(), data))

    @staticmethod
    def config(config, cid):
        c = config["configurable"]
        return {"configurable": dict(thread_id=c["thread_id"], checkpoint_ns=c.get("checkpoint_ns", ""),
                                     checkpoint_id=cid)}

    async def aput(self, config, checkpoint, metadata, new_versions):
        key, cid = self.key(config), checkpoint["id"]
        parent = config["configurable"].get("checkpoint_id")
        async with self.client.pipeline() as pipe:
            pipe.set(key + ":" + cid, self.encode([checkpoint, get_checkpoint_metadata(config, metadata), parent]))
            pipe.zadd(key, {cid: 0})
            ref = json.dumps(self.config(config, cid), separators=(",", ":"))
            pipe.zadd(self.prefix + ":history", {cid + "|" + ref: 0})
            await pipe.execute()
        return self.config(config, cid)

    async def aput_writes(self, config, writes, task_id, task_path=""):
        key = self.key(config) + ":" + config["configurable"]["checkpoint_id"] + ":writes"
        async with self.client.pipeline() as pipe:
            for i, (channel, value) in enumerate(writes):
                idx = WRITES_IDX_MAP.get(channel, i)
                write = pipe.hset if idx < 0 else pipe.hsetnx
                write(key, f"{task_id}:{idx:010}", self.encode([task_id, channel, value]))
            await pipe.execute()

    async def aget_tuple(self, config):
        return await self._read(config)

    async def _read(self, config):
        key = self.key(config)
        cid = config["configurable"].get("checkpoint_id")
        if not cid:
            ids = await self.client.zrevrange(key, 0, 0)
            if not ids:
                return None
            cid = ids[0].decode()
        async with self.client.pipeline() as pipe:
            pipe.get(key + ":" + cid)
            pipe.hgetall(key + ":" + cid + ":writes")
            raw, writes = await pipe.execute()
        if raw is None:
            return None
        cp, meta, parent = self.decode(raw)
        return CheckpointTuple(self.config(config, cid), cp, meta,
                               self.config(config, parent) if parent else None,
                               [tuple(self.decode(writes[k])) for k in sorted(writes)])

    async def alist(self, config, *, filter=None, before=None, limit=None):
        maximum = "(" + before["configurable"]["checkpoint_id"] if before else "+"
        index = self.key(config) if config else self.prefix + ":history"
        while limit is None or limit > 0:
            page = await self.client.zrevrangebylex(index, maximum, "-", start=0, num=64)
            if not page:
                return
            for member in page:
                ref = self.config(config, member.decode()) if config else json.loads(member.split(b"|", 1)[1])
                item = await self._read(ref)
                if item and all(item.metadata.get(k) == v for k, v in (filter or {}).items()):
                    yield item
                    if limit is not None:
                        limit -= 1
                        if not limit:
                            return
            maximum = b"(" + page[-1]
