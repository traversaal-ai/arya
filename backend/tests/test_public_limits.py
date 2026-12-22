"""The limits on a published agent: which address they count, and which
sessions hold a slot."""

import pathlib
import types
import uuid

import pytest
from fastapi import HTTPException
from livekit import api as lk_api
from starlette.requests import Request

import api


def _request(peer="203.0.113.9", headers=None, query=b""):
    return Request({
        "type": "http", "method": "POST", "path": "/", "query_string": query,
        "client": (peer, 1234),
        "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()],
    })


def test_a_direct_caller_cannot_pick_their_own_address(monkeypatch):
    fake = {"X-Forwarded-For": "1.2.3.4"}
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    assert api._client_ip(_request(headers=fake)) == "203.0.113.9"
    assert api._client_ip(_request("172.18.0.1", fake)) == "172.18.0.1"
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://engine.example")
    assert api._client_ip(_request("8.8.8.8", fake)) == "8.8.8.8"


def test_behind_the_proxy_the_address_it_saw_is_used(monkeypatch):
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://engine.example")
    hdr = {"X-Forwarded-For": "6.6.6.6, 198.51.100.7"}  # left one is the caller's
    assert api._client_ip(_request("172.18.0.1", hdr)) == "198.51.100.7"
    assert api._client_ip(_request("172.18.0.1")) == "172.18.0.1"
    monkeypatch.setenv("ARYA_PROXY_HOPS", "2")
    hdr = {"X-Forwarded-For": "6.6.6.6, 198.51.100.7, 172.70.1.1"}
    assert api._client_ip(_request("172.18.0.1", hdr)) == "198.51.100.7"


async def test_the_key_in_the_address_is_not_accepted():
    with pytest.raises(HTTPException) as e:
        await api._resolve_pk(_request(query=b"key=pk_aaaaaaaaaaaaaaaaaaaaaaaa"))
    assert e.value.status_code == 401


async def test_one_address_runs_out_and_the_bridge_does_not(monkeypatch):
    monkeypatch.setenv("ARYA_BRIDGE_TOKEN", "bridge")
    monkeypatch.setattr(api, "_ip_limiter", api._SlidingLimiter(0))
    monkeypatch.setattr(api, "_ip_hour_limiter", api._SlidingLimiter(2, 3600))

    async def resolve(_request):
        raise HTTPException(401, "past the address limit")

    monkeypatch.setattr(api, "_resolve_pk", resolve)

    async def start(**headers):
        with pytest.raises(HTTPException) as e:
            await api.public_start_session(_request(headers=headers))
        return e.value.status_code

    assert [await start() for _ in range(3)] == [401, 401, 429]
    assert await start(**{"X-Arya-Bridge-Token": "bridge"}) == 401
    assert await start(**{"X-Arya-Bridge-Token": "guess"}) == 429


async def test_the_hourly_refusal_is_recorded_for_the_owner(monkeypatch):
    monkeypatch.setattr(api, "_ip_limiter", api._SlidingLimiter(0))
    monkeypatch.setattr(api, "_ip_hour_limiter", api._SlidingLimiter(1, 3600))
    api._ip_hour_limiter.allow("203.0.113.9")
    recorded = []

    async def resolve(_request):
        return {"id": "dep-1"}

    async def record(dep_id, reason):
        recorded.append((dep_id, reason))

    monkeypatch.setattr(api, "_resolve_pk", resolve)
    monkeypatch.setattr(api, "_record_refusal", record)
    with pytest.raises(HTTPException) as e:
        await api.public_start_session(_request())
    assert e.value.status_code == 429 and recorded == [("dep-1", "rate_limited")]


def test_compose_passes_the_public_limits_on():
    compose = (pathlib.Path(__file__).parents[2] / "docker-compose.yml").read_text()
    for name in ("PER_MIN", "PER_IP_PER_MIN", "PER_IP_PER_HOUR"):
        assert f"PUBLIC_SESSION_RATE_{name}: ${{PUBLIC_SESSION_RATE_{name}:-" in compose


class _Pool:
    def __init__(self, rows):
        self.rows, self.closed = rows, []

    async def fetch(self, _sql, *_a):
        return self.rows

    async def execute(self, sql, conv_id):
        assert "ended_at = now()" in sql
        self.closed.append(conv_id)


def _livekit(monkeypatch, rooms):
    """rooms: name -> participant kinds, or an exception to raise."""
    deleted = []

    class Room:
        async def list_participants(self, req):
            found = rooms[req.room]
            if isinstance(found, Exception):
                raise found
            return types.SimpleNamespace(
                participants=[types.SimpleNamespace(kind=k) for k in found])

        async def delete_room(self, req):
            deleted.append(req.room)

    class Client:
        room = Room()

        async def aclose(self):
            pass

    monkeypatch.setattr(api, "_lk_client", Client)
    return deleted


KIND = lk_api.ParticipantInfo.Kind
DEP = {"id": uuid.uuid4(), "max_concurrent_sessions": 3}


def _row(name, settled=True):
    return {"id": name, "room_name": name, "settled": settled}


async def test_sessions_nobody_is_in_give_their_slot_back(monkeypatch):
    deleted = _livekit(monkeypatch, {
        "talking": [KIND.AGENT, KIND.STANDARD], "abandoned": [KIND.AGENT],
        "gone": lk_api.TwirpError("not_found", "no such room", status=404)})
    pool = _Pool([_row("talking"), _row("abandoned"), _row("gone"),
                  _row("joining", settled=False)])
    await api._free_dead_slots(pool, DEP)
    assert pool.closed == ["abandoned", "gone"] and deleted == ["abandoned"]


async def test_nothing_is_closed_when_livekit_cannot_say(monkeypatch):
    _livekit(monkeypatch, {n: OSError("down") for n in "abc"})
    pool = _Pool([_row(n) for n in "abc"])
    await api._free_dead_slots(pool, DEP)
    assert pool.closed == []


async def test_livekit_is_only_asked_when_the_agent_looks_full(monkeypatch):
    monkeypatch.setattr(api, "_lk_client", lambda: pytest.fail("asked"))
    await api._free_dead_slots(_Pool([_row("a"), _row("b")]), DEP)


@pytest.mark.parametrize("public", [True, False])
async def test_pressing_end_frees_the_slot_at_once(monkeypatch, public):
    _livekit(monkeypatch, {})
    written = []

    class Pool:
        async def fetchrow(self, _sql, *_a):
            return {"room_name": "r"}

        async def execute(self, sql, *_a):
            written.append(sql)

    async def get_pool(_dsn):
        return Pool()

    async def resolve(_request):
        return DEP

    monkeypatch.setattr(api.db, "get_pool", get_pool)
    monkeypatch.setattr(api, "_resolve_pk", resolve)
    if public:
        await api.public_end_session(uuid.uuid4(), _request())
    else:
        await api.end_conversation(uuid.uuid4())
    assert "ended_at = COALESCE(ended_at, now())" in written[0]


async def test_the_deployments_list_carries_the_warnings(monkeypatch):
    row = {"id": "d1", "agent_id": "a1", "public_key": "pk_x", "status": "active",
           "allowed_origins": "[]", "branding": "{}", "max_concurrent_sessions": 1,
           "max_sessions_per_day": 1, "max_session_seconds": 1, "show_sources": True,
           "sessions_started": 0, "created_at": None, "updated_at": None,
           "sessions_today": 0, "sessions_open": 0, "sessions_total": 0,
           "last_session_at": None}

    class Pool:
        async def fetch(self, *_a):
            return [row]

    async def get_pool(_dsn):
        return Pool()

    monkeypatch.setattr(api, "_dsn", lambda: "x")
    monkeypatch.setattr(api.db, "get_pool", get_pool)
    monkeypatch.setattr(api.config, "list_saved_agents", lambda: [
        {"id": "a1", "name": "A"}, {"id": "a2", "name": "B"}, {"id": "a3", "name": "C"}])
    monkeypatch.setattr(api.config, "load_saved_agent", lambda i: {
        "id": i, "provider": "gemini" if i == "a3" else "openai"})
    monkeypatch.setattr(api.config, "warnings",
                        lambda cfg: ["ends"] if cfg["provider"] == "openai" else [])
    out = await api.list_deployments(_request(headers={"host": "x"}))
    assert out["deployments"][0]["warnings"] == ["ends"]
    assert [a["warnings"] for a in out["unpublished"]] == [["ends"], []]
