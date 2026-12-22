"""A model stage that fails must be heard: an apology, then a clean end.

These run the SDK's real AgentSession with fake models, because what matters
is which events the SDK really emits when a stage dies. No network, no paid
call, no LiveKit server.
"""

import asyncio

import pytest
from livekit import rtc
from livekit.agents import (
    Agent,
    AgentSession,
    APIConnectionError,
    APIConnectOptions,
    llm,
    stt,
    tts,
)
from livekit.agents.voice import io
from livekit.agents.voice.agent_session import SessionConnectOptions

import call_failure

RETRY, LAST = "Please repeat that.", "Technical problem, goodbye."


class _LLMStream(llm.LLMStream):
    async def _run(self):
        outcome = self._llm.script.pop(0) if self._llm.script else "ok"
        if outcome == "fail":
            raise APIConnectionError("model down", retryable=False)
        self._event_ch.send_nowait(llm.ChatChunk(
            id="1", delta=llm.ChoiceDelta(role="assistant", content="All good.")))


class FakeLLM(llm.LLM):
    def __init__(self, *script):
        super().__init__()
        self.script = list(script)

    def chat(self, *, chat_ctx, tools=None, conn_options=None, **_kw):
        return _LLMStream(self, chat_ctx=chat_ctx, tools=tools or [],
                          conn_options=conn_options or APIConnectOptions(max_retry=0))


class _TTSStream(tts.ChunkedStream):
    async def _run(self, output_emitter):
        self._tts.said.append(self.input_text)
        if self._tts.down:
            raise APIConnectionError("voice down", retryable=False)
        output_emitter.initialize(request_id="r", sample_rate=24000,
                                  num_channels=1, mime_type="audio/pcm")
        output_emitter.push(b"\0\0" * 2400)
        output_emitter.flush()


class FakeTTS(tts.TTS):
    def __init__(self, down=False):
        super().__init__(capabilities=tts.TTSCapabilities(streaming=False),
                         sample_rate=24000, num_channels=1)
        self.down, self.said = down, []

    def synthesize(self, text, *, conn_options=None):
        return _TTSStream(tts=self, input_text=text,
                          conn_options=conn_options or APIConnectOptions(max_retry=0))


class Speaker(io.AudioOutput):
    """Plays instantly and reports it, as the room output would."""

    def __init__(self):
        super().__init__(label="fake", capabilities=io.AudioOutputCapabilities(pause=False),
                         sample_rate=24000)
        self._dur, self._open = 0.0, False

    async def capture_frame(self, frame: rtc.AudioFrame):
        await super().capture_frame(frame)
        if not self._open:
            self._open = True
            self.on_playback_started(created_at=0.0)
        self._dur += frame.duration

    def flush(self):
        super().flush()
        if self._open:
            self._open = False
            self.on_playback_finished(playback_position=self._dur, interrupted=False)
            self._dur = 0.0

    def clear_buffer(self):
        self.flush()


class Call:
    def __init__(self, model, voice):
        opts = APIConnectOptions(max_retry=0, timeout=1.0)
        self.shown, self.reasons, self.room_closed = [], [], asyncio.Event()
        self.voice = voice
        self.session = AgentSession(
            llm=model, tts=voice, vad=None,
            conn_options=SessionConnectOptions(
                llm_conn_options=opts, tts_conn_options=opts))
        self.session.output.audio = Speaker()
        self.guard = call_failure.CallGuard(
            self.session, show=self._show, end_room=self._end_room,
            lines=lambda: (RETRY, LAST),
            on_ending=lambda: self.reasons.append("error"),
            screen_s=0.01, settle_s=0.02,
        ).attach()

    async def _show(self, text):
        self.shown.append(text)

    async def _end_room(self):
        self.room_closed.set()

    async def __aenter__(self):
        await self.session.start(Agent(instructions="x"))
        return self

    async def __aexit__(self, *exc):
        await self.session.aclose()

    async def ask(self, text="hello"):
        await self.session.generate_reply(user_input=text)
        for _ in range(100):  # let the guard say its line, if it has one
            await asyncio.sleep(0.02)
            retry = self.guard._retry
            if (retry is None or retry.done()) and self.guard._ending is None:
                return
            if self.room_closed.is_set():
                return


async def test_one_failed_answer_is_apologised_for_and_the_call_goes_on():
    async with Call(FakeLLM("fail", "ok"), FakeTTS()) as c:
        await c.ask()
        assert c.voice.said == [RETRY]
        assert c.guard.unresolved
        await c.ask("again")
        assert c.voice.said == [RETRY, "All good."]
        assert not c.guard.unresolved and not c.room_closed.is_set()


async def test_the_second_failure_in_a_row_says_goodbye_and_closes_the_room():
    async with Call(FakeLLM("fail", "fail"), FakeTTS()) as c:
        await c.ask()
        await c.ask("again")
        await asyncio.wait_for(c.room_closed.wait(), 5)
        assert c.voice.said == [RETRY, LAST]
        assert c.reasons == ["error"]
        assert c.shown == []  # it was spoken, so it is not shown twice


async def test_failures_with_a_good_answer_between_do_not_add_up():
    async with Call(FakeLLM("fail", "ok", "fail", "ok"), FakeTTS()) as c:
        for _ in range(4):
            await c.ask()
        assert c.voice.said == [RETRY, "All good.", RETRY, "All good."]
        assert not c.guard.ending


async def test_a_dead_voice_is_explained_on_screen_and_the_call_ends():
    async with Call(FakeLLM(), FakeTTS(down=True)) as c:
        c.guard.greeting = "Hi there."
        await c.session.say("Hi there.")
        await asyncio.wait_for(c.room_closed.wait(), 5)
        # The greeting is tried again, not "please repeat that": the caller
        # has not said anything yet.
        assert c.voice.said == ["Hi there.", "Hi there."]
        assert c.shown == [LAST]
        assert c.reasons == ["error"]


async def test_everything_down_still_reaches_the_caller():
    # The audited case: an Open source agent with no model service running.
    async with Call(FakeLLM("fail", "fail", "fail"), FakeTTS(down=True)) as c:
        await c.ask()
        await asyncio.wait_for(c.room_closed.wait(), 5)
        assert c.shown == [LAST]


async def test_a_typed_thread_gets_the_words_without_a_voice():
    session = AgentSession(llm=FakeLLM("fail", "fail"), vad=None)
    session.output.set_audio_enabled(False)
    said, closed = [], asyncio.Event()

    async def end_room():
        closed.set()

    async def show(text):
        said.append(("screen", text))

    @session.on("conversation_item_added")
    def _item(ev):
        if ev.item.role == "assistant":
            said.append(("reply", ev.item.text_content))

    guard = call_failure.CallGuard(
        session, show=show, end_room=end_room, lines=lambda: (RETRY, LAST),
        on_ending=lambda: None, screen_s=0.01, settle_s=0.01).attach()
    await session.start(Agent(instructions="x"))
    await session.generate_reply(user_input="one")
    await asyncio.sleep(0.3)
    assert not guard.ending
    await session.generate_reply(user_input="two")
    await asyncio.wait_for(closed.wait(), 5)
    assert [t for _, t in said] == [RETRY, LAST]
    await session.aclose()


# ── the parts that need no live session ──────────────────────────────────


class _Quiet:
    user_state, agent_state = "listening", "listening"

    def __init__(self):
        self.lines = []

    def on(self, *_a):
        pass

    def say(self, text, **_kw):
        self.lines.append(text)
        fut = asyncio.get_running_loop().create_future()
        fut.set_result(None)
        return fut

    async def interrupt(self):
        pass


def _guard(session):
    out = {"shown": [], "reason": None, "closed": False}

    async def show(t):
        out["shown"].append(t)

    async def close():
        out["closed"] = True

    g = call_failure.CallGuard(
        session, show=show, end_room=close, lines=lambda: (RETRY, LAST),
        on_ending=lambda: out.update(reason="error"), screen_s=0, settle_s=0)
    return g, out


class _Ev:
    def __init__(self, error):
        self.error = error


def _stt_error(exc, recoverable=False):
    return _Ev(stt.STTError(timestamp=0.0, label="x", error=exc, recoverable=recoverable))


async def test_a_retry_in_progress_is_not_a_failure():
    g, out = _guard(_Quiet())
    g._on_error(_stt_error(APIConnectionError("x"), recoverable=True))
    assert not g.unresolved


async def test_lost_speech_asks_once_then_ends():
    s = _Quiet()
    g, out = _guard(s)
    g._on_error(_stt_error(APIConnectionError("x")))
    await g._retry
    assert s.lines == [RETRY]
    g._on_error(_stt_error(APIConnectionError("x")))
    await g._ending
    assert s.lines == [RETRY, LAST] and out["closed"]


async def test_the_same_bad_turn_reported_twice_counts_once():
    s = _Quiet()
    g, _ = _guard(s)
    g._on_error(_stt_error(APIConnectionError("x")))
    g._on_error(_stt_error(APIConnectionError("x")))
    await g._retry
    assert s.lines == [RETRY] and not g.ending


async def test_an_agent_that_can_no_longer_hear_ends_at_once():
    # Only connection errors restart the SDK's listening loop.
    g, out = _guard(_Quiet())
    g._on_error(_stt_error(ValueError("bad frame")))
    await g._ending
    assert out["reason"] == "error" and out["closed"]


async def test_a_voice_that_breaks_in_every_answer_does_not_apologise_for_ever():
    # Each apology plays fine, so the failures are never consecutive.
    s = _Quiet()
    g, out = _guard(s)

    class State:
        def __init__(self, old, new):
            self.old_state, self.new_state = old, new

    for _ in range(call_failure.MAX_TOTAL):
        g._on_error(_Ev(tts.TTSError(timestamp=0.0, label="x",
                                     error=APIConnectionError("x"), recoverable=False)))
        if g._ending:
            break
        await g._retry
        g._on_agent_state(State("listening", "speaking"))
        g._on_agent_state(State("speaking", "listening"))
    await g._ending
    assert len(s.lines) == call_failure.MAX_TOTAL - 1 and out["closed"]


async def test_a_session_the_sdk_closed_is_explained_on_screen():
    s = _Quiet()
    g, out = _guard(s)
    g._on_close(_stt_error(APIConnectionError("x")))
    await g._ending
    assert s.lines == [] and out["shown"] == [LAST] and out["closed"]


async def test_a_normal_close_says_nothing():
    g, out = _guard(_Quiet())
    g._on_close(_Ev(None))
    assert not g.ending


async def test_the_screen_line_uses_the_transcript_stream():
    sent = {}

    class P:
        async def send_text(self, text, *, topic, attributes):
            sent.update(text=text, topic=topic, attributes=attributes)

    class R:
        local_participant = P()

    assert await call_failure.show_on_screen(R(), "hello")
    assert sent["topic"] == "lk.transcription" and sent["text"] == "hello"
    assert sent["attributes"]["lk.segment_id"].startswith("notice_")


@pytest.mark.parametrize("key", ["failure_retry", "failure_ended"])
def test_the_lines_exist_in_the_catalog(key):
    import catalog
    assert catalog.SEEDS["prompt_blocks"][key].strip()
