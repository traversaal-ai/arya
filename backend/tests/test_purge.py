"""Deleting an agent, and the retention period, leave nothing behind. Both
need a database (ARYA_TEST_DSN or DATABASE_URL) and skip without one. They
only touch rows they made: the retention test uses a cut-off of a hundred
years, so it cannot delete a developer's own calls."""

import json
import uuid

import visitors
from test_visitors import _counts, _seed_call, pool  # noqa: F401 (fixture)

TABLES = ("tool_events", "rag_events", "turn_metrics")


async def _seed_agent(conn, agent_id):
    cid, room = await _seed_call(conn, "u")
    await conn.execute(
        "UPDATE conversations SET metadata = metadata || $2::jsonb WHERE id = $1",
        cid, json.dumps({"agent_id": agent_id}))
    for t in ("tool_events", "rag_events"):
        await conn.execute(
            f"UPDATE {t} SET agent_id = $1 WHERE room_name = $2", agent_id, room)
    await conn.execute(
        "INSERT INTO turn_metrics (room_name, agent_id, metric_type)"
        " VALUES ($1, $2, 'LLMMetrics')", room, agent_id)
    dep, channel = uuid.uuid4(), f"chan-{uuid.uuid4().hex[:8]}"
    await conn.execute(
        "INSERT INTO deployments (id, public_key, agent_id) VALUES ($1, $2, $3)",
        dep, f"pk_{dep.hex}", agent_id)
    await conn.execute(
        "INSERT INTO channels (id, deployment_id, type) VALUES ($1, $2, 'whatsapp')",
        channel, dep)
    await conn.execute(
        "INSERT INTO channel_threads (channel_id, external_user) VALUES ($1, '1')",
        channel)
    await conn.execute(
        "INSERT INTO channel_events (wamid, channel_id, direction, kind)"
        " VALUES ($1, $2, 'in', 'text')", f"w-{channel}", channel)
    await conn.execute(
        "INSERT INTO session_refusals (deployment_id, reason, window_start)"
        " VALUES ($1, 'x', now())", dep)
    return cid, room, dep, channel


async def _left(conn, agent_id, seeded):
    cid, room, dep, channel = seeded
    out = await _counts(conn, [cid], [room])
    for t in TABLES:
        out[t] = await conn.fetchval(f"SELECT count(*) FROM {t} WHERE agent_id=$1", agent_id)
    for t, column, value in (("channels", "id", channel), ("channel_threads", "channel_id", channel),
                             ("channel_events", "channel_id", channel),
                             ("session_refusals", "deployment_id", dep)):
        out[t] = await conn.fetchval(f"SELECT count(*) FROM {t} WHERE {column} = $1", value)
    return out


async def test_deleting_an_agent_leaves_no_records(pool):  # noqa: F811
    gone, kept = (f"agent-{uuid.uuid4().hex[:8]}" for _ in range(2))
    async with pool.acquire() as conn, conn.transaction():
        a, b = await _seed_agent(conn, gone), await _seed_agent(conn, kept)
        assert await visitors.purge_agent_rows(conn, gone) == 1
        left, other = await _left(conn, gone, a), await _left(conn, kept, b)
        # The key stays on record so it is never issued again.
        assert await conn.fetchval("SELECT count(*) FROM deployments WHERE id=$1", a[2]) == 1
        await visitors.purge_agent_rows(conn, kept)
        await conn.execute("DELETE FROM deployments WHERE id = ANY($1::uuid[])", [a[2], b[2]])
    assert left == {k: 0 for k in left}, left
    assert other == {k: 1 for k in other}, other


async def test_retention_deletes_old_calls_and_spares_new_ones(pool):  # noqa: F811
    agent = f"agent-{uuid.uuid4().hex[:8]}"
    async with pool.acquire() as conn:
        old, new = await _seed_agent(conn, agent), await _seed_agent_calls(conn, agent)
        ancient = "now() - interval '200 years'"
        await conn.execute(
            f"UPDATE conversations SET started_at={ancient}, ended_at={ancient} WHERE id=$1", old[0])
        for t in TABLES:
            await conn.execute(f"UPDATE {t} SET created_at={ancient} WHERE room_name=$1", old[1])
        await conn.execute(f"UPDATE channel_events SET created_at={ancient} WHERE channel_id=$1", old[3])
    try:
        assert await visitors.purge_expired_rows(pool, 36500) == 1
        async with pool.acquire() as conn:
            left = await _counts(conn, [old[0]], [old[1]])
            kept = await _counts(conn, [new[0]], [new[1]])
            metrics = await conn.fetchval(
                "SELECT count(*) FROM turn_metrics WHERE room_name=$1", old[1])
        assert left == {k: 0 for k in left} and metrics == 0
        assert kept == {k: 1 for k in kept}
    finally:
        async with pool.acquire() as conn:
            await visitors.purge_agent_rows(conn, agent)
            await conn.execute("DELETE FROM deployments WHERE id = $1", old[2])


async def _seed_agent_calls(conn, agent_id):
    cid, room = await _seed_call(conn, "u")
    await conn.execute(
        "UPDATE conversations SET metadata = metadata || $2::jsonb WHERE id = $1",
        cid, json.dumps({"agent_id": agent_id}))
    return cid, room
