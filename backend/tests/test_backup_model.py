"""The backup language model: who may be one, how it is built, and that it
really answers when the main model fails or stays silent."""

import asyncio

import pytest
from livekit.agents import APIConnectionError, llm

import config
import providers

KEYS = {"openai": "sk-test", "groq": "gsk-test", "gemini": "AIza-test"}


def _cfg(main="openai", /, **backup):
    return {"provider": main, "llm": {"model": "gpt-4o", "backup": backup}}


def _llm(cfg, keys=KEYS):
    return providers.build_session(cfg, keys, has_tools=True, text_only=True).llm


# ── building it ──────────────────────────────────────────────────────────


async def test_an_agent_without_a_backup_is_built_as_before():
    assert not isinstance(_llm({"provider": "openai"}), llm.FallbackAdapter)
    assert not isinstance(_llm(_cfg()), llm.FallbackAdapter)


@pytest.mark.parametrize("main,backup", [
    ("openai", "gemini"), ("openai", "groq"), ("gemini", "openai"),
    ("local", "openai"), ("groq", "local"),
])
async def test_the_backup_sits_behind_the_main_model(main, backup):
    both = _llm(_cfg(main, provider=backup))
    assert isinstance(both, llm.FallbackAdapter)
    first, second = both._llm_instances
    alone = {p: _llm({"provider": p}) for p in (main, backup)}
    assert type(first) is type(alone[main]) and type(second) is type(alone[backup])
    # The main provider's model name must not reach the backup's provider.
    assert second.model == alone[backup].model
    assert both._attempt_timeout == config.BACKUP_AFTER_S


async def test_the_owner_can_name_the_model_and_the_wait():
    both = _llm(_cfg(provider="groq", model="some-model", after_s=4))
    assert both._llm_instances[1].model == "some-model"
    assert both._attempt_timeout == 4


@pytest.mark.parametrize("backup,keys,said", [
    ({"provider": "openai"}, KEYS, "different provider"),
    ({"provider": "nope"}, KEYS, "isn't supported"),
    ({"provider": "groq"}, {"openai": "sk-test"}, "Groq API key"),
    ({"provider": "groq", "after_s": 1}, KEYS, "between 3 and 20"),
    ({"provider": "groq", "after_s": "8"}, KEYS, "between 3 and 20"),
])
async def test_a_backup_that_cannot_work_is_reported_and_never_stops_a_call(
        backup, keys, said):
    cfg = _cfg(**backup)
    assert any(said in p for p in config.validate(cfg, keys))
    assert config.start_problems(cfg, keys) == []
    assert not isinstance(_llm(cfg, keys), llm.FallbackAdapter)


# ── using it ─────────────────────────────────────────────────────────────


class _Model(llm.LLM):
    """Says its line; or fails, before or after the first words; or hangs."""

    def __init__(self, line="", fail=False, hang=False):
        super().__init__()
        self.line, self.fail, self.hang, self.asked = line, fail, hang, 0

    def chat(self, *, chat_ctx, tools=None, conn_options=None, **kw):
        self.asked += 1
        return _Stream(self, chat_ctx=chat_ctx, tools=tools or [],
                       conn_options=conn_options)


class _Stream(llm.LLMStream):
    async def _run(self):
        m = self._llm
        if m.hang:
            await asyncio.wait_for(asyncio.sleep(30), self._conn_options.timeout)
        if m.line:
            self._event_ch.send_nowait(llm.ChatChunk(
                id="1", delta=llm.ChoiceDelta(role="assistant", content=m.line)))
        if m.fail:
            raise APIConnectionError("down", retryable=False)


async def _ask(monkeypatch, main, backup, after_s=0.2):
    """One question through the session the worker would build."""
    monkeypatch.setattr(providers, "_backup_llm",
                        lambda *a: {"llm": backup, "after_s": after_s})
    monkeypatch.setattr(providers.openai, "LLM", lambda **kw: main)
    chat = llm.ChatContext.empty()
    chat.add_message(role="user", content="hello")
    said = ""
    async with _llm({"provider": "openai"}).chat(chat_ctx=chat) as stream:
        async for chunk in stream:
            said += (chunk.delta.content or "") if chunk.delta else ""
    return said


async def test_the_main_model_answers_while_it_works(monkeypatch):
    backup = _Model("backup")
    assert await _ask(monkeypatch, _Model("main"), backup) == "main"
    assert backup.asked == 0


async def test_the_backup_answers_when_the_main_model_fails(monkeypatch):
    assert await _ask(monkeypatch, _Model(fail=True), _Model("backup")) == "backup"


async def test_the_backup_answers_when_the_main_model_is_silent(monkeypatch):
    assert await _ask(monkeypatch, _Model(hang=True), _Model("backup")) == "backup"


async def test_an_answer_already_started_is_not_started_again(monkeypatch):
    backup = _Model("backup")
    with pytest.raises(APIConnectionError):
        await _ask(monkeypatch, _Model("half an ans", fail=True), backup)
    assert backup.asked == 0
