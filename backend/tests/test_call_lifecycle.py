"""One whole call through the worker's own entrypoint, with a fake room and
fake models: how it starts, how it is refused, and what is recorded when it
ends. No network, no database, no LiveKit server."""

import asyncio
import json
import time
import types
import uuid

import pytest
from livekit import rtc
from livekit.agents import AgentSession, function_tool, llm
from test_call_failure import FakeLLM, FakeTTS, Speaker
from test_write_gate import _Scripted

import agent
import call_failure
import catalog
import config
import connectors
import db
import memory as memory_mod
import providers
import write_gate

CONV = str(uuid.uuid4())


class Pool:
    """Keeps what the worker writes to conversations.metadata."""

    def __init__(self):
        self.patches, self.closed = [], False

    async def fetch(self, *_a):
        return []

    async def fetchrow(self, sql, *_a):
        return {"id": uuid.UUID(CONV), "metadata": json.dumps({"user_id": "u1"})}

    async def fetchval(self, *_a):
        return None

    async def execute(self, sql, *args):
        if sql.startswith("UPDATE conversations"):
            self.closed = self.closed or "ended_at" in sql
            if len(args) > 1:
                self.patches.append(json.loads(args[1]))
            elif '"ended_reason": "error"' in sql:
                self.patches.append({"ended_reason": "error"})

    @property
    def meta(self):
        out = {}
        for p in self.patches:
            out.update(p)
        return out


class Room:
    name = "conv-test"

    def __init__(self):
        self.handlers, self.shown = {}, []
        self.local_participant = self

    def on(self, name):
        def deco(fn):
            self.handlers[name] = fn
            return fn
        return deco

    def register_byte_stream_handler(self, topic, handler):
        self.handlers[topic] = handler

    async def send_text(self, text, *, topic, attributes=None):
        if topic == "lk.transcription":
            self.shown.append(text)


class Ctx:
    def __init__(self, **meta):
        self.room = Room()
        self.job = types.SimpleNamespace(metadata=json.dumps(
            {"agent_id": "a1", "conversation_id": CONV, **meta}))
        self.api = types.SimpleNamespace(room=self)
        self.callbacks, self.deleted, self.log_context_fields = [], asyncio.Event(), {}

    def is_fake_job(self):
        return False

    def add_shutdown_callback(self, cb):
        self.callbacks.append(cb)

    async def connect(self):
        pass

    async def wait_for_participant(self):
        return None

    async def delete_room(self, _req=None):
        self.deleted.set()

    def shutdown(self, reason=""):
        self.down = reason

    async def hang_up(self, reason=rtc.DisconnectReason.CLIENT_INITIATED):
        self.room.handlers["participant_disconnected"](types.SimpleNamespace(
            kind=rtc.ParticipantKind.Value("PARTICIPANT_KIND_STANDARD"),
            disconnect_reason=reason))

    async def finish(self):
        await asyncio.gather(*(cb() for cb in self.callbacks))


class LocalSession(AgentSession):
    async def start(self, agent, **room):
        self.room_options = room
        return await super().start(agent)


@pytest.fixture
def world(monkeypatch, tmp_path):
    w = types.SimpleNamespace(pool=Pool(), llm=FakeLLM(), tts=FakeTTS(), sessions=[],
                              speaker=Speaker,
                              cfg={"id": "a1", "name": "A", "provider": "openai",
                                   "greeting": "Hello there.", "instructions": "x"})

    async def get_pool(_dsn):
        return w.pool

    def build_session(cfg, keys, *, has_tools, text_only=False):
        s = LocalSession(llm=w.llm, tts=w.tts, vad=None)
        s.output.audio = w.speaker()
        w.sessions.append(s)
        return s

    monkeypatch.setattr(db, "get_pool", get_pool)
    monkeypatch.setattr(config, "BACKEND_DIR", tmp_path)
    monkeypatch.setattr(config, "load_keys", lambda: {"openai": "sk-test"})
    monkeypatch.setattr(config, "load_saved_agent", lambda _id: w.cfg)
    monkeypatch.setattr(providers, "build_session", build_session)
    monkeypatch.setattr(call_failure, "SCREEN_S", 0.01)
    monkeypatch.setattr(call_failure.refuse, "__kwdefaults__",
                        {"screen_s": 0.01, "join_s": 1.0})
    monkeypatch.setattr(catalog, "openai_retired", lambda m, today=None: False)
    return w


# ── calls that cannot start ──────────────────────────────────────────────


async def test_a_missing_key_is_said_not_crashed_on(world, monkeypatch):
    monkeypatch.setattr(config, "load_keys", lambda: {})
    ctx = Ctx()
    await agent.my_agent(ctx)
    assert "OpenAI API key is missing" in ctx.room.shown[0]
    assert ctx.deleted.is_set() and not world.sessions
    assert world.pool.meta["ended_reason"] == "error" and world.pool.closed


async def test_a_visitor_is_not_told_which_key(world, monkeypatch):
    monkeypatch.setattr(config, "load_keys", lambda: {})
    ctx = Ctx(deployment_id=str(uuid.uuid4()))
    await agent.my_agent(ctx)
    assert ctx.room.shown == [catalog.SEEDS["prompt_blocks"]["start_failed"]]


async def test_an_agent_that_cannot_be_loaded_is_not_replaced(world, monkeypatch):
    monkeypatch.setattr(config, "load_saved_agent", lambda _id: None)
    ctx = Ctx()
    await agent.my_agent(ctx)
    assert "'a1' could not be loaded" in ctx.room.shown[0] and ctx.deleted.is_set()


async def test_a_room_without_an_agent_gets_no_template(world, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "ACTIVE_PATH", tmp_path / "none.json")
    ctx = Ctx(agent_id=None)
    await agent.my_agent(ctx)
    assert "No agent is active" in ctx.room.shown[0] and not world.sessions
    # The screens still have something to show on first run.
    assert config.load_active()["id"]


async def test_a_crash_during_setup_does_not_strand_the_caller(world, monkeypatch):
    def broken(*_a, **_kw):
        raise ValueError("bad settings")

    monkeypatch.setattr(providers, "build_session", broken)
    ctx = Ctx()
    await agent.my_agent(ctx)
    assert ctx.room.shown and ctx.deleted.is_set()


def test_an_unreadable_saved_agent_is_missing_not_an_exception(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path)
    (tmp_path / "broken.json").write_text("{")
    assert config.load_saved_agent("broken") is None


# ── how a call ends ──────────────────────────────────────────────────────


async def test_hanging_up_during_the_greeting_is_recorded(world, monkeypatch):
    class Endless(Speaker):
        def flush(self):  # the greeting is still being played
            pass

    monkeypatch.setattr(world, "speaker", Endless)
    ctx = Ctx()
    task = asyncio.create_task(agent.my_agent(ctx))
    for _ in range(200):
        await asyncio.sleep(0.01)
        if world.tts.said:
            break
    assert world.tts.said == ["Hello there."] and not task.done()
    await ctx.hang_up()
    await ctx.finish()
    assert world.pool.meta["ended_reason"] == "user_ended" and world.pool.closed
    task.cancel()


async def test_a_call_with_no_working_model_is_an_error_not_a_hang_up(world):
    world.llm.script = ["fail"]
    ctx = Ctx()
    await agent.my_agent(ctx)
    await world.sessions[0].generate_reply(user_input="hello")
    # The caller gives up after the first apology, before the call is ended.
    await ctx.hang_up()
    await ctx.finish()
    assert world.pool.meta["ended_reason"] == "error"
    await world.sessions[0].aclose()


async def test_two_failures_end_the_call(world):
    world.llm.script = ["fail", "fail"]
    ctx = Ctx()
    await agent.my_agent(ctx)
    s = world.sessions[0]
    await s.generate_reply(user_input="hello")
    await asyncio.sleep(1.5)
    await s.generate_reply(user_input="hello?")
    await asyncio.wait_for(ctx.deleted.wait(), 5)
    blocks = catalog.SEEDS["prompt_blocks"]
    assert world.tts.said[0] == "Hello there."
    # The voice is given the line sentence by sentence.
    said = " ".join(world.tts.said[1:])
    assert blocks["failure_retry"] in said and blocks["failure_ended"] in said
    await ctx.finish()
    assert world.pool.meta["ended_reason"] == "error"
    await s.aclose()


async def test_the_time_limit_ends_a_call_that_is_not_quiet(world, monkeypatch):
    real_sleep = asyncio.sleep
    monkeypatch.setattr(agent.asyncio, "sleep",
                        lambda s, *a: real_sleep(min(s, 0.05), *a))
    ctx = Ctx(max_session_seconds=0.3)
    await agent.my_agent(ctx)
    s = world.sessions[0]
    # Idle for well under the inactivity limit: the caller is active.
    await asyncio.wait_for(ctx.deleted.wait(), 5)
    said = " ".join(world.tts.said)
    blocks = catalog.SEEDS["prompt_blocks"]
    assert blocks["time_limit_signoff"] in said
    assert "haven't heard from you" not in said
    await ctx.finish()
    assert world.pool.meta["ended_reason"] == "time_limit"
    await s.aclose()


# ── getting to the greeting ──────────────────────────────────────────────


async def test_memory_and_connectors_do_not_wait_for_each_other(world, monkeypatch):
    world.cfg |= {"memory": {"enabled": True}, "connectors": [{"id": "c"}]}
    monkeypatch.setattr(config, "load_keys", lambda: {"openai": "sk", "mem0": "m"})
    seen = {}

    class Memory:
        def __init__(self, *_a, **_kw):
            pass

        async def recall(self, *_a, **_kw):
            seen["recall"] = time.monotonic()
            await asyncio.sleep(0.5)
            return ["Likes tea"]

        def remember(self, *_a):
            pass

    async def load_attached(_pool, _cfg):
        return []

    async def build_toolsets(*_a, **_kw):
        seen["connectors"] = time.monotonic()
        await asyncio.sleep(0.5)
        return [], []

    monkeypatch.setattr(memory_mod, "Memory", Memory)
    monkeypatch.setattr(connectors, "load_attached", load_attached)
    monkeypatch.setattr(connectors, "build_toolsets", build_toolsets)
    monkeypatch.setattr(connectors, "prompt_block", lambda *_a, **_kw: "\nCONNECTORS")
    monkeypatch.setattr(connectors, "dead_jobs", lambda *_a: [])
    await agent.my_agent(Ctx())
    assert abs(seen["recall"] - seen["connectors"]) < 0.4
    text = world.sessions[0].current_agent.instructions
    assert text.index("Likes tea") < text.index("CONNECTORS")  # order kept
    await world.sessions[0].aclose()


# ── documents that answer nothing ────────────────────────────────────────


def _assistant(web):
    a = agent.Assistant.__new__(agent.Assistant)
    a._cfg = {"id": "a1", "rag": {"enabled": True, "min_score": 0.5, "timeout_s": 0.05}}
    a._keys, a._inject_rag, a._web_on = {}, True, web
    return a


@pytest.mark.parametrize("web", [False, True])
@pytest.mark.parametrize("outcome", ["empty", "weak", "slow", "broken"])
async def test_the_model_is_told_when_the_documents_gave_nothing(monkeypatch, web, outcome):
    async def retrieve(*_a):
        if outcome == "slow":
            await asyncio.sleep(1)
        if outcome == "broken":
            raise ConnectionError("down")
        return [] if outcome == "empty" else [
            {"score": 0.1, "filename": "f", "text": "t", "doc_id": "d", "chunk_index": 0}]

    monkeypatch.setattr(agent, "_retrieve", retrieve)
    monkeypatch.setattr(agent, "_log_rag", lambda _r: None)
    msg = llm.ChatMessage(role="user", content=["What does a boiler service cost?"])
    await _assistant(web).on_user_turn_completed(llm.ChatContext.empty(), msg)
    assert "returned nothing" in msg.text_content
    assert ("web_search" in msg.text_content) is web
    # History, memory and the judge still see only the caller's words.
    assert agent._without_excerpts(msg.text_content) == "What does a boiler service cost?"


async def test_a_pin_is_masked_in_the_search_log_and_the_search(monkeypatch):
    searched, logged = [], []

    async def retrieve(query, *_a):
        searched.append(query)
        return []

    monkeypatch.setattr(agent, "_retrieve", retrieve)
    monkeypatch.setattr(agent, "_log_rag", logged.append)
    ctx = llm.ChatContext.empty()
    ctx.add_message(role="assistant", content="What is your PIN?")
    msg = llm.ChatMessage(role="user", content=["it's 4 8 2 1"])
    await _assistant(False).on_user_turn_completed(ctx, msg)
    assert "4 8 2 1" not in searched[0] and "4 8 2 1" not in logged[0]["query"]
    # The model that answers the caller still gets what they said.
    assert agent._without_excerpts(msg.text_content) == "it's 4 8 2 1"


# ── scoring after the call ───────────────────────────────────────────────


async def test_scoring_never_outlives_its_budget_and_leaves_a_record(world, monkeypatch):
    world.cfg |= {"evals": {"enabled": True, "judges": ["accuracy"]}}
    monkeypatch.setenv("EVALS_TIMEOUT_S", "0.5")

    class Stuck(FakeLLM):
        model = "stuck"

        def chat(self, **kw):
            stream = super().chat(**kw)

            async def never(self=stream):
                await asyncio.sleep(60)
            stream.collect = never
            return stream

    monkeypatch.setattr(providers, "build_judge_llm", lambda *_a, **_kw: Stuck())
    ctx = Ctx()
    await agent.my_agent(ctx)
    for i in range(12):
        await world.sessions[0].generate_reply(user_input=f"Question number {i}?")
    t0 = time.monotonic()
    await ctx.finish()
    # 12 answers, two models each: 8 seconds apiece used to make this
    # outlast the worker's 90 second shutdown grace.
    assert time.monotonic() - t0 < 3
    first, last = [p["evals"] for p in world.pool.patches if "evals" in p]
    assert first["error"].startswith("unfinished")  # what a kill would leave
    assert last["partial"] is True and last["turns_total"] == 12
    assert "error" not in last
    await world.sessions[0].aclose()


# ── a typed message or a photo is an answer too ──────────────────────────


async def _until(ready):
    for _ in range(300):
        if ready():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the turn did not finish")


@pytest.mark.parametrize("how", ["typed", "photo"])
async def test_the_caller_can_confirm_without_speaking(world, monkeypatch, how):
    """Through the worker's own handlers: these turns never reach
    session.history, so session.run() would prove nothing here."""
    monkeypatch.setattr(write_gate, "TRANSCRIPT_GRACE_S", 0.1)
    done = []

    async def book(raw_arguments: dict):
        done.append(raw_arguments)
        return "done"

    tool = function_tool(book, raw_schema={
        "name": "book_table", "description": "d",
        "parameters": {"type": "object", "properties": {"date": {}}}})
    conn = {"row": {"tools": []}, "entry": {}, "toolset": types.SimpleNamespace(tools=[tool])}
    connectors._gate_writes(conn, write_gate.Gate())
    call = [("book_table", '{"date": "2026-12-24"}')]
    world.llm = _Scripted([call, "Shall I book it?", call, "Booked."])
    ctx = Ctx(**({"channel": "whatsapp"} if how == "photo" else {}))
    await agent.my_agent(ctx)
    s = world.sessions[0]
    await s.current_agent.update_tools(conn["toolset"]._tools)

    async def say(text):
        left = len(world.llm.script) - 2  # one tool call, one sentence
        if how == "typed":
            await s.room_options["room_input_options"].text_input_cb(
                s, types.SimpleNamespace(text=text))
        else:
            class Photo:
                info = types.SimpleNamespace(attributes={"caption": text})

                async def __aiter__(self):
                    yield b"jpeg"

            ctx.room.handlers["arya.attachments"](Photo(), "customer")
        await _until(lambda: len(world.llm.script) == left and s.agent_state == "listening")

    await say("book a table for the 24th")
    assert done == []
    await say("yes please")
    assert done == [{"date": "2026-12-24"}]
    await s.aclose()
