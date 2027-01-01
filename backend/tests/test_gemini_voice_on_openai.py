"""An OpenAI agent with a Gemini voice: OpenAI listens and thinks, Google
speaks. OpenAI's own voices end on 6 January 2027, and before this the only
way off them was to move the whole agent to another company."""

import asyncio
import datetime
import importlib.util
import json
import types as pytypes

import pytest
from livekit.plugins import google, openai

import catalog
import config
import media
import providers

KEYS = {"openai": "sk-test", "groq": "gsk-test", "gemini": "AIza-test"}
LAST, ENDED = datetime.date(2027, 1, 5), datetime.date(2027, 1, 6)
MIXED = {"provider": "openai", "tts": {
    "provider": "gemini", "model": "gemini-3.8-flash-tts", "voice": "Charon"}}


@pytest.fixture
def voices_ended(monkeypatch):
    real = catalog.openai_retired
    monkeypatch.setattr(catalog, "openai_retired",
                        lambda m, today=None: real(m, today or ENDED))


async def test_only_the_voice_changes_company():
    s = providers.build_session(MIXED, KEYS, has_tools=True)
    assert isinstance(s.tts, google.beta.GeminiTTS)
    assert s.tts._opts.model == "gemini-3.8-flash-tts"
    assert s.tts._opts.voice_name == "Charon"
    assert isinstance(s.stt, openai.STT) and isinstance(s.llm, openai.LLM)
    own = providers.build_session({"provider": "openai"}, KEYS, has_tools=True)
    assert isinstance(own.tts, openai.TTS)


async def test_messages_do_not_need_the_voice_key():
    s = providers.build_session(MIXED, KEYS | {"gemini": ""}, has_tools=True, text_only=True)
    assert s.tts is None
    assert config.start_problems(MIXED, KEYS | {"gemini": ""}, text_only=True) == []


def test_the_agent_can_take_calls_after_openais_voices_end(voices_ended):
    assert config.start_problems(MIXED, KEYS) == []
    old = {"provider": "openai", "tts": {"voice": "onyx"}}
    assert "gpt-4o-mini-tts" in config.start_problems(old, KEYS)[0]
    (missing,) = config.start_problems(MIXED, KEYS | {"gemini": ""})
    assert "Google API key is missing" in missing


def test_nothing_goes_to_google_unless_the_owner_chose_it(voices_ended):
    for tts in ({}, {"voice": "alloy"}, {"model": "gpt-4o-mini-tts"}, {"model": "tts-1"}):
        assert config.openai_agent_voice({"tts": tts})["provider"] == "openai"


def test_the_voice_is_no_longer_warned_about():
    (hearing,) = config.warnings(MIXED, datetime.date(2026, 12, 22))
    assert "speech to text" in hearing and "another model" in hearing


def test_a_new_agent_starts_with_a_voice_that_works():
    assert config.new_agent_voice(LAST)["provider"] == "openai"
    new = config.new_agent_voice(ENDED)
    assert new["provider"] == "gemini" and new["model"] == "gemini-3.8-flash-tts"
    assert new["voice"] in catalog.SEEDS["gemini_models"]["voices"]


def test_every_openai_voice_has_a_gemini_one_arya_offers():
    offered = catalog.SEEDS["gemini_models"]["voices"]
    for voice in catalog._OPENAI_VOICES_FULL:
        assert catalog.gemini_voice_for(voice) in offered
    assert catalog.gemini_voice_for("onyx") == "Charon"
    assert catalog.gemini_voice_for("Kore") == "Kore"
    # A half-written config still gets a real pair.
    v = config.openai_agent_voice({"tts": {
        "provider": "gemini", "model": "gpt-4o-mini-tts", "voice": "nova"}})
    assert v == {"provider": "gemini", "model": "gemini-3.8-flash-tts",
                 "voice": "Callirrhoe"}


async def test_a_whatsapp_reply_uses_each_company_with_its_own_key(monkeypatch):
    ep = providers.speech_endpoint(MIXED, KEYS)
    assert ep["provider"] == "openai" and ep["api_key"] == "sk-test"
    assert ep["stt_model"].startswith("gpt-")
    seen = {}

    async def generate(**kw):
        seen.update(kw)
        audio = pytypes.SimpleNamespace(data=b"\x00\x00" * 100, mime_type="audio/L16;rate=24000")
        part = pytypes.SimpleNamespace(inline_data=audio)
        return pytypes.SimpleNamespace(candidates=[pytypes.SimpleNamespace(
            content=pytypes.SimpleNamespace(parts=[part]))])

    def client(endpoint):
        seen["key"] = endpoint["api_key"]
        return pytypes.SimpleNamespace(aio=pytypes.SimpleNamespace(
            models=pytypes.SimpleNamespace(generate_content=generate)))

    monkeypatch.setattr(media, "_genai_client", client)
    data, mime = await media.synthesize(ep, "Your order is on its way.")
    assert mime == "audio/wav" and data[:4] == b"RIFF"
    assert seen["key"] == "AIza-test" and seen["model"] == "gemini-3.8-flash-tts"


# ── scripts/move_voices.py ───────────────────────────────────────────────


@pytest.fixture
def script(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "agents")
    monkeypatch.setattr(config, "ACTIVE_PATH", tmp_path / "active-agent.json")
    monkeypatch.setattr(config, "load_keys", lambda: KEYS)
    spec = importlib.util.spec_from_file_location(
        "move_voices", config.BACKEND_DIR / "scripts" / "move_voices.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for cfg in (
        {"id": "shop", "name": "Shop", "provider": "openai", "greeting": "Hi",
         "tts": {"model": "gpt-4o-mini-tts", "voice": "onyx"}},
        {"id": "clinic", "name": "Clinic", "tts": {"voice": "nova"}},
        {"id": "done", "name": "Done", **MIXED},
        {"id": "g", "name": "Gemini agent", "provider": "gemini"},
    ):
        config.save_agent(cfg)
    config.save_active({"id": "shop", "name": "Shop", "provider": "openai",
                        "greeting": "Edited", "tts": {"voice": "onyx"}})
    return module


def _files(tmp_path):
    return {p: p.read_text() for p in tmp_path.rglob("*.json")}


def test_the_script_only_lists_until_told_to_apply(script, tmp_path, capsys):
    before = _files(tmp_path)
    assert script.run([], "", False) == 1
    out = capsys.readouterr().out
    assert "onyx" in out and "Charon" in out and "Clinic" in out
    assert "Gemini agent" not in out and "2 to change" in out
    assert _files(tmp_path) == before


def test_the_script_changes_the_voice_and_nothing_else(script, tmp_path):
    assert script.run([], "", True) == 0
    shop = config.load_saved_agent("shop")
    assert shop["tts"] == {"provider": "gemini", "model": "gemini-3.8-flash-tts",
                           "voice": "Charon"}
    assert shop["greeting"] == "Hi" and shop["provider"] == "openai"
    assert config.load_saved_agent("clinic")["tts"]["voice"] == "Callirrhoe"
    assert config.active_agent()["greeting"] == "Edited"
    assert config.active_agent()["tts"]["provider"] == "gemini"
    # The old voice is still there to go back to.
    first = json.loads((tmp_path / "agents/versions/shop/1.json").read_text())
    assert first["config"]["tts"]["voice"] == "onyx"
    assert script.run([], "", False) == 0


def test_the_script_stops_without_a_key_or_with_a_wrong_voice(script, tmp_path, monkeypatch):
    before = _files(tmp_path)
    assert script.run([], "Alloy", True) == 2
    monkeypatch.setattr(config, "load_keys", lambda: {"gemini": ""})
    assert script.run([], "", True) == 2
    assert _files(tmp_path) == before


def test_the_script_can_change_one_agent(script):
    assert script.run(["clinic"], "Kore", True) == 0
    assert config.load_saved_agent("clinic")["tts"]["voice"] == "Kore"
    assert config.load_saved_agent("shop")["tts"]["voice"] == "onyx"


def test_the_script_runs_without_a_database(script, monkeypatch, capsys):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    asyncio.run(script._stored_catalogs())
    assert "built-in model list" in capsys.readouterr().out
