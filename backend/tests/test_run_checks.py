"""What the owner is told before a call, and when a document fails: services
that are not running, settings that cannot work, scores that are partial."""

import collections
import datetime
import json
import types
import uuid

import httpx
import openai
import pytest
from fastapi import HTTPException

import api
import catalog
import config
import insights_series
import rag

LOCAL = {"id": "a", "provider": "local", "local": {"backend": "ollama"}}


@pytest.fixture
def ports(monkeypatch):
    """Which hosts answer; everything else refuses the connection."""
    up: dict = {}
    asked = []

    def handler(request):
        asked.append(str(request.url))
        reply = up.get(request.url.host)
        if reply is None:
            raise httpx.ConnectError("refused")
        if isinstance(reply, Exception):
            raise reply
        return httpx.Response(reply)

    real = httpx.AsyncClient
    monkeypatch.setattr(api.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setenv("OLLAMA_URL", "http://ollama:11434")
    monkeypatch.setenv("EMBEDDINGS_URL", "http://ollama:11434")
    monkeypatch.setenv("SPEACHES_URL", "http://speaches:8000")
    return types.SimpleNamespace(up=up, asked=asked)


async def test_local_models_that_are_down_are_named_with_the_command(ports):
    speech, brain = sorted(await api._offline_problems(LOCAL), key=len, reverse=True)
    assert "the language model" in brain and api.START_OLLAMA in brain
    assert "speech to text and the voice" in speech and api.START_SPEACHES in speech
    assert len(ports.asked) == 2  # one question per service


async def test_a_busy_or_unhappy_server_counts_as_running(ports):
    ports.up |= {"ollama": httpx.ReadTimeout("slow"), "speaches": 500}
    assert await api._offline_problems(LOCAL) == []


async def test_a_cloud_agent_asks_nothing(ports):
    cfg = {"provider": "openai", "rag": {"enabled": False, "embedding_profile": "nomic"}}
    assert await api._offline_problems(cfg) == [] and ports.asked == []


async def test_local_document_search_is_checked_on_any_provider(ports):
    cfg = {"provider": "openai", "rag": {"enabled": True, "embedding_profile": "nomic"}}
    (problem,) = await api._offline_problems(cfg)
    assert "document search" in problem and api.START_OLLAMA in problem
    cfg["rag"]["embedding_profile"] = "openai"
    assert await api._offline_problems(cfg) == []


async def test_own_servers_are_checked_where_the_api_can_see_them(ports):
    cfg = {"provider": "local", "local": {"backend": "vllm", "vllm": {
        "llm_url": "http://gpu.example:8001", "stt_url": "http://localhost:9000"}}}
    ports.up["speaches"] = 200
    assert await api._offline_problems(cfg) == [
        "Nothing answers at http://gpu.example:8001/v1, which runs the language model."]


async def test_preview_gets_both_kinds_of_problem(ports, monkeypatch):
    async def rows():
        return None

    monkeypatch.setattr(api, "_connections_snapshot", rows)
    monkeypatch.setattr(config, "load_keys", dict)
    problems = await api._owner_problems(LOCAL | {"memory": {"enabled": True}})
    assert "Mem0" in problems[0] and "not running" in problems[1]


async def test_a_call_that_cannot_start_is_refused_with_the_reason(monkeypatch):
    monkeypatch.setattr(config, "load_keys", dict)
    monkeypatch.setattr(config, "active_agent", lambda: None)
    with pytest.raises(HTTPException) as e:
        await api.start_conversation(None)
    assert e.value.status_code == 409 and "No agent is active" in e.value.detail
    monkeypatch.setattr(config, "active_agent", lambda: {"id": "a", "provider": "groq"})
    with pytest.raises(HTTPException) as e:
        await api.start_conversation(None)
    assert "Groq API key is missing" in e.value.detail


# ── documents ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("profile", "says"), [
    ("nomic", api.START_OLLAMA), ("openai", "api.openai.com")])
async def test_a_failed_document_names_what_to_start(monkeypatch, profile, says):
    async def embed(*_a, **_kw):
        raise openai.APIConnectionError(request=httpx.Request("POST", "http://x"))

    async def execute(*_a):
        pass

    async def fetchval(*_a):
        return 1

    cfg = {"rag": {"embedding_profile": profile}}
    monkeypatch.setattr(config, "load_active", lambda: cfg)
    monkeypatch.setattr(config, "load_keys", dict)
    monkeypatch.setattr(api, "minio", types.SimpleNamespace(fget_object=lambda *_a: None),
                        raising=False)
    monkeypatch.setattr(rag, "extract_text", lambda *_a: "some text")
    monkeypatch.setattr(rag, "embed_texts", embed)
    with pytest.raises(RuntimeError) as e:
        await api.process_doc(
            types.SimpleNamespace(execute=execute, fetchval=fetchval),
            {"id": uuid.uuid4(), "filename": "a.txt", "object_key": "k"})
    assert says in str(e.value) and "Connection error" not in str(e.value)


@pytest.mark.parametrize("overlap", [100, 250, -1])
def test_an_overlap_that_never_advances_is_refused(overlap):
    with pytest.raises(ValueError, match="overlap"):
        rag.chunk("x" * 500, size=100, overlap=overlap)
    cfg = {"rag": {"chunk_size": 100, "chunk_overlap": overlap}}
    assert any("overlap" in p for p in config.validate(cfg, {"openai": "k"}))


def test_normal_chunking_is_untouched():
    assert rag.chunk("abcdefgh", size=4, overlap=2) == ["abcd", "cdef", "efgh", "gh"]
    assert config.validate({"rag": {"chunk_size": 4000}}, {"openai": "k"}) == []
    # Only one of the two set: judged against the other's default.
    assert config.validate({"rag": {"chunk_size": 100}}, {"openai": "k"})


def test_the_score_cut_off_follows_the_embedding_model():
    def cut(**r):
        return config.rag_min_score({"rag": r})

    assert cut(embedding_profile="nomic") == 0.55
    assert cut(embedding_profile="openai") == 0.25
    assert cut(embedding_profile="openai", min_score=0.55) == 0.25  # old templates
    assert cut(embedding_profile="openai", min_score=0.4) == 0.4
    assert cut(embedding_profile="nomic", min_score=0) == 0


def test_templates_can_read_documents_without_the_local_service():
    for path in config.TEMPLATES_DIR.glob("*.json"):
        cfg = json.loads(path.read_text())
        assert cfg.get("provider", "openai") == "openai", path.name
        assert cfg["rag"]["embedding_profile"] == "openai", path.name
        assert cfg["rag"]["min_score"] is None, path.name


# ── the bank template, and what a score or an ending means ───────────────


def test_the_bank_template_books_nothing_until_a_calendar_is_attached():
    cfg = config.load_template("finance")
    assert not any(cfg["tools"].values())
    assert cfg["connectors_wanted"] == ["calcom"]
    assert "Never say a callback is booked" in cfg["instructions"]


def test_a_failed_call_has_its_own_ending():
    assert "error" in insights_series.ENDINGS
    assert catalog.SEEDS["prompt_blocks"]["start_failed"]


async def test_the_quality_trend_leaves_out_calls_scored_in_part(monkeypatch):
    now = datetime.datetime.now(datetime.UTC)

    def row(evals):
        return collections.defaultdict(lambda: None) | {
            "id": uuid.uuid4(), "started_at": now, "ended_at": now, "turns": 1,
            "voice": True, "doc_cited_turns": 0, "evals": json.dumps(evals)}

    class Pool:
        async def fetch(self, sql, *_a):
            if "AS doc_cited_turns" not in sql:
                return []
            return [row({"score": 0.9}), row({"score": 1.0, "partial": True})]

        async def fetchrow(self, *_a):
            return collections.defaultdict(lambda: None)

        async def fetchval(self, *_a):
            return None

    async def get_pool(_dsn):
        return Pool()

    monkeypatch.setattr(api.db, "get_pool", get_pool)
    monkeypatch.setattr(api, "_dsn", lambda: "")
    out = await api.insights_summary()
    trend = next(v for k, v in out.items() if "trend" in k)
    assert out["calls"] == 2 and [t["score"] for t in trend] == [0.9]
