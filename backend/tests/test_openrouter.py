"""The openrouter provider: an OpenRouter-hosted brain between the bundled
Speaches ears and voice, behind one key. No network: sessions are built,
never started."""

import catalog
import config
import insights_breakdown
import providers


def test_openrouter_is_a_supported_provider():
    assert "openrouter" in catalog.SUPPORTED_PROVIDERS
    assert catalog.get("openrouter_defaults")["llm_model"]


def test_validate_needs_the_key():
    problems = config.validate({"provider": "openrouter"}, {})
    assert "OpenRouter API key is missing — add it in Options." in problems


def test_validate_passes_with_key_and_default_model():
    assert config.validate({"provider": "openrouter"}, {"openrouter": "sk-or-x"}) == []
    assert config.validate(
        {"provider": "openrouter", "openrouter": {"llm_model": "openai/gpt-4.1-mini"}},
        {"openrouter": "sk-or-x"},
    ) == []


def test_validate_reports_a_blank_model():
    problems = config.validate(
        {"provider": "openrouter", "openrouter": {"llm_model": "  "}},
        {"openrouter": "sk-or-x"},
    )
    assert any("OpenRouter needs a model name" in p for p in problems)


def test_evals_follow_the_agent_onto_openrouter():
    cfg = {"provider": "openrouter", "evals": {"enabled": True}}
    assert config.validate(cfg, {"openrouter": "sk-or-x"}) == []
    judge = providers.build_judge_llm(cfg, {"openrouter": "sk-or-x"})
    assert judge is not None and judge.provider == "openrouter.ai"
    assert providers.build_judge_llm(cfg, {}) is None


async def test_session_uses_openrouter_brain_and_speaches_speech():
    cfg = {"provider": "openrouter", "openrouter": {"llm_model": "anthropic/x"}}
    s = providers.build_session(cfg, {"openrouter": "sk-or-x"}, has_tools=True)
    assert s.llm.model == "anthropic/x"
    assert s.llm.provider == "openrouter.ai"
    assert type(s.tts) is providers._LocalTTS
    assert s.stt.model == catalog.get("local_defaults")["stt_model"]


async def test_text_only_session_has_only_the_brain():
    s = providers.build_session(
        {"provider": "openrouter"}, {"openrouter": "sk-or-x"},
        has_tools=False, text_only=True,
    )
    assert s.stt is None and s.tts is None
    assert s.llm.model == catalog.get("openrouter_defaults")["llm_model"]


def test_speech_endpoint_is_the_bundled_speaches():
    ep = providers.speech_endpoint({"provider": "openrouter"}, {"openrouter": "sk-or-x"})
    d = catalog.get("local_defaults")
    assert ep["base_url"] == ep["tts_base_url"] == config.speaches_url() + "/v1"
    assert ep["api_key"] == "not-needed"  # the OpenRouter key never goes to Speaches
    assert ep["stt_model"] == d["stt_model"]
    assert ep["tts_model"] == d["speaches_tts_model"]
    assert ep["voice"] == d["voice"]


def test_insights_names_openrouter():
    assert insights_breakdown.provider_label("openrouter.ai") == "OpenRouter"
