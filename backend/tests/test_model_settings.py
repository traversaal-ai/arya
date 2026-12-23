"""How each provider is wired: how long a stuck model may keep a caller
waiting, when the caller may cut in, and which models are still alive."""

import asyncio
import datetime
import time

import pytest
from livekit import rtc
from livekit.agents import APITimeoutError, stt

import catalog
import config
import providers

KEYS = {"openai": "sk-test", "groq": "gsk-test", "gemini": "AIza-test"}


def _build(provider, **cfg):
    return providers.build_session({"provider": provider, **cfg}, KEYS, has_tools=True)


@pytest.fixture
async def slow_server():
    """Accepts a request and never answers it."""
    held = []

    async def handle(reader, writer):
        held.append(writer)
        await reader.read(1)
        await asyncio.sleep(30)

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1"
    for w in held:
        w.close()
    server.close()


# ── waiting on a stuck model ─────────────────────────────────────────────


async def test_local_stages_give_up_well_under_a_minute():
    o = _build("local").conn_options
    waits = [c.timeout * (c.max_retry + 1) for c in
             (o.stt_conn_options, o.llm_conn_options, o.tts_conn_options)]
    assert waits == [20, 30, 20]


async def test_hosted_stages_retry_once_not_three_times():
    for provider in ("openai", "groq", "gemini"):
        o = _build(provider).conn_options
        assert o.llm_conn_options.max_retry == o.tts_conn_options.max_retry == 1
    # Batch speech to text sits on the caller's turn; a stream reconnects
    # in the background and keeps the SDK's patience.
    assert _build("groq").conn_options.stt_conn_options.max_retry == 1
    assert _build("openai").conn_options.stt_conn_options.max_retry == 3


def _short_waits(monkeypatch):
    opts = providers.APIConnectOptions(timeout=0.3, max_retry=0)
    monkeypatch.setattr(providers, "LOCAL_CONN_OPTIONS", providers.SessionConnectOptions(
        stt_conn_options=opts, llm_conn_options=opts, tts_conn_options=opts))
    return opts


async def test_the_local_voice_limit_is_the_one_that_applies(slow_server, monkeypatch):
    # The plugin sends its own 30s read limit with every request.
    opts = _short_waits(monkeypatch)
    voice = providers._LocalTTS(model="m", voice="v", base_url=slow_server,
                                response_format="wav")
    t0 = time.monotonic()
    with pytest.raises(APITimeoutError):
        async for _ in voice.synthesize("hello", conn_options=opts):
            pass
    assert time.monotonic() - t0 < 5
    await voice.aclose()


async def test_the_local_hearing_limit_is_the_one_that_applies(slow_server, monkeypatch):
    opts = _short_waits(monkeypatch)
    s = _build("local", local={"backend": "vllm", "vllm": {
        "stt_url": slow_server, "llm_url": slow_server, "llm_model": "m"}})
    frame = rtc.AudioFrame(b"\0\0" * 1600, 16000, 1, 1600)
    t0 = time.monotonic()
    with pytest.raises(APITimeoutError):
        await s.stt.recognize(frame, conn_options=opts)
    assert time.monotonic() - t0 < 5


# ── cutting in ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("provider,cfg,streams", [
    ("openai", {}, True),
    ("gemini", {}, True),
    ("groq", {}, False),
    ("local", {}, False),
    ("openai", {"stt": {"realtime": False}}, False),
])
async def test_the_interruption_rule_follows_the_speech_to_text(provider, cfg, streams):
    s = _build(provider, **cfg)
    assert s.stt.capabilities.streaming is streams
    rule = s.options.interruption
    assert (rule["min_words"] == 2) is streams
    if not streams:
        # Words arrive only after the caller stops, so only time can count.
        assert rule["min_words"] == 0 and rule["min_duration"] == 0.5


class DeafStream(stt.RecognizeStream):
    async def _run(self):
        await asyncio.sleep(3600)


class DeafSTT(stt.STT):
    """Never hears a word and never opens a connection."""

    def __init__(self):
        super().__init__(capabilities=stt.STTCapabilities(
            streaming=True, interim_results=True))

    async def _recognize_impl(self, *_a, **_kw):
        raise NotImplementedError

    def stream(self, *, conn_options=None, **_kw):
        return DeafStream(stt=self, conn_options=providers.APIConnectOptions())


@pytest.mark.parametrize("provider,cut", [("groq", True), ("openai", False)])
async def test_speech_without_words_stops_a_batch_agent(provider, cut):
    """The SDK's own check, run while the agent is speaking and the caller
    has started to: no transcript exists yet. On batch speech to text there
    will be none until they stop, so the sound alone has to be enough."""
    from test_call_failure import FakeLLM, FakeTTS, Speaker

    built = _build(provider)
    session = providers.AgentSession(
        stt=DeafSTT(), llm=FakeLLM(), tts=FakeTTS(), vad=None,
        turn_handling=providers.TurnHandlingOptions(
            interruption=dict(built.options.interruption) | {
                "resume_false_interruption": False}))

    class Endless(Speaker):
        def flush(self):  # still talking: playback never finishes by itself
            pass

        def clear_buffer(self):
            super().flush()

    session.output.audio = Endless()
    from livekit.agents import Agent
    await session.start(Agent(instructions="x"))
    handle = session.say("A long answer.")
    for _ in range(50):
        await asyncio.sleep(0.02)
        if session.agent_state == "speaking":
            break
    assert session.agent_state == "speaking"
    session._aec_warmup_remaining = 0
    session._activity._interrupt_by_audio_activity()
    assert handle.interrupted is cut
    await session.interrupt(force=True)
    await session.aclose()


class _Speech:
    interrupted, allow_interruptions = False, True


class _Busy:
    def __init__(self, min_words, speech):
        self.current_speech = speech
        self.options = type("O", (), {"interruption": {"min_words": min_words}})


def test_one_word_over_a_busy_agent_is_not_an_interruption():
    busy = _Busy(0, _Speech())
    assert providers.is_backchannel("Sure.", busy)
    assert not providers.is_backchannel("Please stop.", busy)
    assert not providers.is_backchannel("", busy)


def test_one_word_answers_still_count_when_the_agent_is_quiet():
    assert not providers.is_backchannel("Yes.", _Busy(0, None))


def test_a_streaming_session_leaves_counting_to_the_sdk():
    assert not providers.is_backchannel("Sure.", _Busy(2, _Speech()))


# ── models with an end date ──────────────────────────────────────────────

BEFORE, AFTER = datetime.date(2027, 1, 13), datetime.date(2027, 1, 14)


def test_a_saved_model_works_until_its_last_day_then_is_replaced():
    assert catalog.openai_model("gpt-4o-mini", BEFORE) == "gpt-4o-mini"
    assert catalog.openai_model("gpt-4o-mini", AFTER) == "gpt-5.6-luna"
    assert catalog.openai_model("my-finetune", AFTER) == "my-finetune"


def test_no_default_language_model_is_retiring():
    shipped = {catalog.SEEDS["openai_defaults"]["llm_model"]}
    for tpl in config.list_templates():
        model = (config.load_template(tpl["id"]).get("llm") or {}).get("model")
        if model:
            shipped.add(model)
    for fallback in (False, True):
        shipped.add(providers.build_judge_llm(
            {"provider": "openai"}, KEYS, fallback=fallback).model)
    assert not shipped & set(catalog.OPENAI_RETIRES)


def test_a_stored_catalog_loses_what_openai_switched_off():
    old = {"stt": [], "tts": [], "llm": [
        {"id": "gpt-5-mini", "temperature": False}, {"id": "gpt-4o-mini"}]}
    now = catalog._without_retired("openai_models", old, AFTER)
    assert [m["id"] for m in now["llm"]] == ["gpt-5.6-luna"]
    assert now["llm"][0]["reasoning_effort"] == "none"
    before = catalog._without_retired("openai_models", old, BEFORE)
    assert [m["id"] for m in before["llm"]] == ["gpt-5.6-luna", "gpt-4o-mini"]
    assert catalog._without_retired(
        "openai_defaults", {"llm_model": "gpt-4o-mini", "voice": "alloy"}, AFTER,
    ) == {"llm_model": "gpt-5.6-luna", "voice": "alloy"}


async def test_the_replacement_is_called_with_its_own_flags(monkeypatch):
    # An older stored catalog does not list the new model at all.
    monkeypatch.setattr(catalog, "openai_model", lambda m, today=None: "gpt-5.6-luna")
    monkeypatch.setitem(catalog._cache, "openai_models", {
        **catalog.SEEDS["openai_models"], "llm": [{"id": "gpt-4o-mini"}]})
    s = _build("openai", llm={"model": "gpt-4o-mini", "temperature": 0.4})
    assert s.llm._opts.reasoning_effort == "none"
    assert not isinstance(s.llm._opts.temperature, float)


def test_a_switched_off_voice_is_a_problem_not_a_silent_call(monkeypatch):
    cfg = {"provider": "openai"}
    monkeypatch.setattr(catalog, "openai_retired", lambda m, today=None: False)
    assert config.validate(cfg, KEYS) == []
    monkeypatch.setattr(catalog, "openai_retired",
                        lambda m, today=None: m == "gpt-4o-mini-tts")
    assert "gpt-4o-mini-tts" in config.validate(cfg, KEYS)[0]


def test_a_messaging_channel_does_not_need_a_voice(monkeypatch):
    """WhatsApp threads are text. They must not stop on the day OpenAI
    switches its voice models off."""
    monkeypatch.setattr(catalog, "openai_retired", lambda m, today=None: True)
    cfg = {"provider": "openai"}
    assert config.start_problems(cfg, KEYS)
    assert config.start_problems(cfg, KEYS, text_only=True) == []
    assert config.validate(cfg, KEYS, text_only=True) == []
    assert config.start_problems(cfg, {}, text_only=True)  # still needs its key


DAY = datetime.date


def test_the_owner_hears_about_a_switch_off_before_it_happens():
    cfg = {"provider": "openai"}
    voice, hearing = config.warnings(cfg, DAY(2026, 12, 22))
    assert "'gpt-4o-mini-tts' on 6 January 2027" in voice and "Gemini" in voice
    assert "26 February 2027" in hearing
    # On the day it is a problem (start_problems), no longer a warning.
    assert "gpt-4o-mini-tts" not in " ".join(config.warnings(cfg, DAY(2027, 1, 6)))
    assert config.warnings({"provider": "gemini"}) == []
    # A language model has a replacement and is switched by itself.
    assert not any("gpt-4o'" in w for w in config.warnings(
        cfg | {"llm": {"model": "gpt-4o"}}, DAY(2026, 12, 22)))


def test_the_warning_blocks_nothing(monkeypatch):
    monkeypatch.setattr(catalog, "openai_retired", lambda m, today=None: False)
    assert config.warnings({"provider": "openai"})
    assert config.validate({"provider": "openai"}, KEYS) == []


# ── the judge ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("model,takes", [
    ("gpt-4.1-mini", True), ("openai/gpt-oss-120b", True),
    ("gpt-5.6-luna", False), ("gpt-6-luna", False), ("gpt-7-next", False),
    ("o4-mini", False),
    ("gemini-3.5-flash-lite", False), ("gemini-3.9-new", False),
])
def test_the_judge_is_sent_a_temperature_only_where_it_is_accepted(model, takes):
    assert providers.judge_kwargs(model) == ({"temperature": 0.0} if takes else {})


def test_the_openai_judge_does_not_reason():
    judge = providers.build_judge_llm({"provider": "openai"}, KEYS)
    assert judge._opts.reasoning_effort == "none"
    # The SDK's own judges leave temperature out only for this family.
    assert "gpt-5" in judge.model
