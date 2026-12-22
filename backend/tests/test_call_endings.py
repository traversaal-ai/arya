"""How a call ends by itself: the silence warning, the sign-off, and the
visitor time limit (max_session_seconds on a deployment).

The worker's own entry point, my_agent, runs here from start to finish
against a stand-in room and voice session, with a clock that jumps instead of
waiting. What is checked is what a caller and the business see: the words
spoken, when the room closes, and the reason saved with the conversation.
"""

import asyncio
import json
import time
import types

import pytest
from livekit import rtc
from livekit.agents import llm as lk_llm

import agent
import catalog
import config
import db
import providers

WARN = "Are you there?"
BYE = "Goodbye now."


class FakeSession(rtc.EventEmitter):
    """The parts of AgentSession that my_agent uses. No speech, no model."""

    user_state = agent_state = "listening"
    usage = None

    def __init__(self, clock):
        super().__init__()
        self._clock = clock
        self.said: list[tuple[float, str]] = []

    async def start(self, **_):
        pass

    async def interrupt(self, **_):
        pass

    def say(self, text, **_):
        self.said.append((self._clock.t, text))
        done = asyncio.get_running_loop().create_future()
        done.set_result(None)
        return done

    def caller_says(self, text="and another thing"):
        self.emit("conversation_item_added", types.SimpleNamespace(
            item=lk_llm.ChatMessage(role="user", content=[text])))


class FakePool:
    """Remembers what was written; finds nothing."""

    def __init__(self):
        self.writes: list[tuple] = []

    async def execute(self, sql, *args):
        self.writes.append((sql, *args))

    async def fetch(self, *_):
        return []

    async def fetchrow(self, *_):
        return None


class Clock:
    def __init__(self):
        self.t = 1000.0


async def run_call(monkeypatch, tmp_path, *, inactivity_s, cap_s=None,
                   caller=None, max_s=600):
    """One call. `caller(session, elapsed)` runs every time the worker
    sleeps, to speak or not. Returns what happened, with times in seconds
    from the start; closed_at is None if the call was still up at max_s."""
    clock = Clock()
    start = clock.t
    session = FakeSession(clock)
    pool = FakePool()
    closed = asyncio.Event()
    out = types.SimpleNamespace(closed_at=None, said=[], saved={})

    async def sleep(seconds, *_):
        clock.t += seconds
        if caller:
            caller(session, clock.t - start)
        if clock.t - start > max_s:
            closed.set()
            await asyncio.Event().wait()  # parked until the call is shut down
        await asyncio.sleep(0)

    async def get_pool(_dsn):
        return pool

    async def delete_room(_req):
        out.closed_at = clock.t - start
        closed.set()

    async def refresh(*_, **__):
        pass

    cfg = {
        "id": "a1", "name": "Test agent", "provider": "openai",
        "instructions": "Be brief.", "greeting": "Hello.",
        "session": {"inactivity_timeout_s": inactivity_s,
                    "inactivity_warning_text": WARN, "signoff_text": BYE},
    }
    monkeypatch.setattr(config, "BACKEND_DIR", tmp_path)
    monkeypatch.setattr(config, "load_keys", lambda: {"openai": "sk-test"})
    monkeypatch.setattr(config, "load_saved_agent", lambda _id: cfg)
    monkeypatch.setattr(db, "get_pool", get_pool)
    monkeypatch.setattr(catalog, "refresh", refresh)
    monkeypatch.setattr(providers, "build_session", lambda *_, **__: session)
    monkeypatch.setattr(agent, "time", types.SimpleNamespace(
        **{**vars(time), "monotonic": lambda: clock.t}))
    monkeypatch.setattr(agent, "asyncio", types.SimpleNamespace(
        **{**vars(asyncio), "sleep": sleep}))

    room = rtc.EventEmitter()
    room.name = "conv-test"
    room.local_participant = types.SimpleNamespace(send_text=refresh)
    shutdown = []
    ctx = types.SimpleNamespace(
        room=room,
        job=types.SimpleNamespace(metadata=json.dumps(
            {"agent_id": "a1", "max_session_seconds": cap_s})),
        api=types.SimpleNamespace(
            room=types.SimpleNamespace(delete_room=delete_room)),
        add_shutdown_callback=shutdown.append,
        shutdown=lambda **_: closed.set(),
        connect=refresh,
    )
    await agent.my_agent(ctx)
    await asyncio.wait_for(closed.wait(), 10)
    await asyncio.sleep(0)
    for callback in shutdown:
        await callback()
    out.said = [(t - start, text) for t, text in session.said]
    for sql, *args in pool.writes:
        if "ended_at = now()" in sql:
            out.saved = json.loads(args[1])
    return out


def _when(out, text):
    return next((t for t, said in out.said if said == text), None)


async def test_a_silent_caller_is_warned_then_the_call_closes(monkeypatch, tmp_path):
    out = await run_call(monkeypatch, tmp_path, inactivity_s=60)
    assert [text for _, text in out.said] == ["Hello.", WARN, BYE]
    # The warning comes 30 seconds before the end; the clock ticks in fives.
    assert 30 <= _when(out, WARN) <= 35
    assert 60 <= out.closed_at <= 65
    assert out.saved["ended_reason"] == "inactivity"


async def test_a_caller_who_answers_the_warning_keeps_the_call(monkeypatch, tmp_path):
    spoke = []

    def caller(session, elapsed):
        if elapsed >= 45 and not spoke:
            spoke.append(elapsed)
            session.caller_says("yes, still here")

    out = await run_call(monkeypatch, tmp_path, inactivity_s=60, caller=caller)
    # A full new silence period from the answer, with its own warning.
    assert [text for _, text in out.said].count(WARN) == 2
    assert spoke[0] + 60 <= out.closed_at <= spoke[0] + 65


async def test_a_talking_caller_is_never_warned_or_closed(monkeypatch, tmp_path):
    out = await run_call(monkeypatch, tmp_path, inactivity_s=60, max_s=900,
                         caller=lambda s, _: s.caller_says())
    assert out.closed_at is None
    assert [text for _, text in out.said] == ["Hello."]


async def test_the_time_limit_ends_a_quiet_call(monkeypatch, tmp_path):
    out = await run_call(monkeypatch, tmp_path, inactivity_s=600, cap_s=100,
                         max_s=900, caller=lambda s, t: t <= 20 and s.caller_says())
    assert out.closed_at is not None and out.closed_at >= 100
    # Before the silence timeout would have done it.
    assert out.closed_at < 600
    # The caller hears a closing line first. Its wording is the app's own.
    assert len(out.said) == 2 and out.said[1][0] >= 100
    assert out.saved["ended_reason"] == "time_limit"


@pytest.mark.xfail(raises=AssertionError, strict=False, reason=(
    "point 35: the limit is only checked once the caller has gone quiet."
    " Remove this mark when that fix is merged."))
async def test_the_time_limit_ends_a_call_that_never_goes_quiet(monkeypatch, tmp_path):
    out = await run_call(monkeypatch, tmp_path, inactivity_s=60, cap_s=100,
                         max_s=400, caller=lambda s, _: s.caller_says())
    assert out.closed_at is not None and out.closed_at <= 160
    assert out.saved["ended_reason"] == "time_limit"
