"""Exercise authorization and stale confirmations using disposable Redis checkpoints."""
import asyncio
import json
import secrets
import tempfile
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx
from runner import SandboxBackend
import refund_api as api

ROOT = Path(__file__).resolve().parents[1]
A, B = "ORD-20261201-001", "ORD-20261202-002"
START = f"{A} 杯刷退一件，寄错了"


async def exercise_session(db, backend, keys, session, initial):
    now = [0]
    app = api.create_app(database=db, backend=backend, accounts=keys, clock=lambda: now[0])
    prefix = f"/sessions/{session}"
    headers = lambda user: {"Authorization": "Bearer " + keys[user]}
    async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        async def call(data, status=200, user="U-1001", confirm=False):
            result = await client.post(prefix + ("/confirm" if confirm else "/messages"),
                                       json=data, headers=headers(user) if user else {})
            assert result.status_code == status, (status, result.text)
            assert result.headers["cache-control"] == "no-store"
            return result.json()

        async def msg(text):
            return await call({"text": text})

        async def submit(review, status=200, user="U-1001"):
            return await call({"review_id": review}, status, user, True)

        if initial is None:
            assert (await client.get("/orders")).status_code == 401
            assert not backend.tool_trace
            for owner, expected in [("U-1001", {A, B, "ORD-20261203-003"}),
                                    ("U-2002", {"ORD-20261204-004"})]:
                response = await client.get("/orders", headers=headers(owner))
                assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
                assert response.json()["user_id"] == owner
                assert {item["order"] for item in response.json()["orders"]} == expected
                assert all(item["products"] for item in response.json()["orders"])
            reads = len(backend.tool_trace)
            await call({"text": START}, 401, None)
            for field in ("user_id", "agent_config", "java_base_url", "request_id"):
                denied = await call({"text": START, field: "U-1001"}, 422)
                assert A not in str(denied)
            assert len(backend.tool_trace) == reads
            draft = await msg(START)
            old = draft["review"]["review_id"]
            assert draft["review"]["amount_cents"] == 1500
            assert backend.tool_trace[-1]["arguments"]["trace_id"] == draft["trace_id"]
            await submit(old, 409, "U-2002")
            await call({"text": "确认"}, 409)
            new = await msg("改成两件")
            assert new["review"]["amount_cents"] == 3000
            assert new["review"]["changes"] == {"quantity": {"from": 1, "to": 2},
                                                "amount_cents": {"from": 1500, "to": 3000}}
            await submit(old, 409)
            await call({"review_id": new["review"]["review_id"], "quantity": 1}, 422, confirm=True)
            now[0] += 301
            await submit(new["review"]["review_id"], 409)
            resumed = await msg("继续申请")
            assert "review" not in await msg(f"查{B}的退款记录")
            await submit(resumed["review"]["review_id"], 409)
            assert not backend.get_snapshot(A)["new_tickets"]
            return (await msg("继续申请"))["review"]["review_id"]

        current = await msg("继续申请")
        await submit(initial, 409)
        token = current["review"]["review_id"]
        assert current["review"]["quantity"] == 2
        real = backend.call_tool
        entered, release = asyncio.Event(), asyncio.Event()

        async def delayed(name, args):
            if name == "create_aftersales_ticket":
                entered.set()
                await release.wait()
            return await real(name, args)

        with patch.object(backend, "call_tool", delayed):
            task = asyncio.create_task(submit(token))
            try:
                await asyncio.wait_for(entered.wait(), 10)
                await asyncio.gather(*(submit(token, 409) for _ in range(20)))
            finally:
                release.set()
                done = await task
        assert done["stage"] == "submitted"
        assert done["ticket"]["order"] == A and done["ticket"]["quantity"] == 2
        assert done["ticket"]["amount_cents"] == 3000 and done["ticket"]["id"]
        await submit(token, 409)
        tickets = backend.get_snapshot(A)["new_tickets"]
        assert len(tickets) == 1 and tickets[0]["quantity"] == 2
        assert len([r for r in backend.tool_trace if r["tool"] == "create_aftersales_ticket"]) == 1
        return done


async def recovery(db, keys, committed):
    fault = "TIMEOUT_AFTER_COMMIT" if committed else "TIMEOUT_BEFORE_COMMIT"
    backend = SandboxBackend(faults={"create_outcomes": [fault],
                                     "lookup_outcomes": ["TIMEOUT"]})
    app = api.create_app(database=db, backend=backend, accounts=keys)
    prefix = f"/sessions/{uuid4()}"
    async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
            headers={"Authorization": "Bearer " + keys["U-1001"]}) as client:
        async def post(action, body):
            response = await client.post(prefix + action, json=body)
            assert response.status_code == 200, response.text
            return response.json()

        draft = await post("/messages", {"text": START})
        uncertain = await post("/confirm", {"review_id": draft["review"]["review_id"]})
        assert uncertain["review"]["action"] == "recover"
        unchanged = await post("/messages", {"text": "改成两件"})
        assert unchanged["review"]["quantity"] == 1
        result = await post("/confirm", {"review_id": unchanged["review"]["review_id"]})
        if committed:
            assert result["stage"] == "submitted" and result["ticket"]["amount_cents"] == 1500
        else:
            assert result["review"]["action"] == "submit"
            assert result["review"]["authorization"]["requestId"] == draft["review"]["authorization"]["requestId"]
            assert not backend.get_snapshot(A)["new_tickets"]
        assert sum(r["tool"] == "create_aftersales_ticket" for r in backend.tool_trace) == 1
    scoped = api.ScopedTools(backend, "U-1001", "test")
    for name, args in (("create_aftersales_ticket", {}), ("get_order_detail", {"user_id": "U-2002"}),
                       ("get_ticket_by_request_id", {}), ("unknown", {})):
        try:
            await scoped.call_tool(name, args)
        except api.HTTPException as e:
            assert e.status_code == 403
        else:
            raise AssertionError(name)


async def main():
    keys = {u: secrets.token_hex(24) for u in ("U-1001", "U-2002")}
    session = uuid4()
    backend = SandboxBackend()
    with tempfile.TemporaryDirectory(dir=ROOT / ".local") as directory, patch.object(api.logger, "info") as log:
        db = str(Path(directory) / "review.redis")
        stale = await exercise_session(db, backend, keys, session, None)
        await exercise_session(db, backend, keys, session, stale)
        await recovery(db, keys, committed=True)
        await recovery(db, keys, committed=False)
        records = [json.loads(c.args[1]) for c in log.call_args_list if c.args[0] == "refund_event %s"]
        assert all(x not in str(records) for x in (*keys.values(), stale, START, A, B, "U-1001"))
        assert sum(r.get("decision") == "busy" for r in records) == 20
        print("PASS", len(records), "HTTP requests, isolation, expiry, restart, 20 duplicates, timeout recovery")


if __name__ == "__main__":
    asyncio.run(main())
