"""An owner can see what an agent was before an edit and go back to it. The
history holds no secrets, stays small, and goes when the agent goes."""

import json

import pytest
from fastapi.testclient import TestClient

import api
import versions
from test_import_limits import _zip

CFG = {"id": "a1", "name": "Mia", "provider": "openai", "greeting": "Hello",
       "instructions": "Be kind.", "tts": {"voice": "sage"}}


@pytest.fixture
def server(monkeypatch, tmp_path):
    class Pool:
        async def fetch(self, *_a):
            return []

        async def execute(self, *_a):
            pass

    async def get_pool(_dsn):
        return Pool()

    monkeypatch.setenv("ARYA_ADMIN_TOKEN", "t")
    monkeypatch.setattr(api.config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(api.config, "ACTIVE_PATH", tmp_path / "active-agent.json")
    monkeypatch.setattr(api.config, "AGENTS_DIR", tmp_path / "agents")
    monkeypatch.setattr(api.config, "load_keys", lambda: {})
    monkeypatch.setattr(api.db, "get_pool", get_pool)
    return TestClient(api.app, headers={"X-Arya-Admin-Token": "t"})


def _save(server, **changes):
    r = server.put("/api/agents/active", json={"config": CFG | changes})
    assert r.status_code == 200, r.text
    return r.json()


def _list(server, agent_id="a1"):
    r = server.get(f"/api/agents/{agent_id}/versions")
    assert r.status_code == 200, r.text
    return r.json()["versions"]


def test_each_save_that_changes_something_is_a_version(server):
    _save(server)
    _save(server)
    _save(server, greeting="Good morning", tts={"voice": "alloy"})
    new, old = _list(server)
    assert (new["number"], new["current"], new["changes"]) == (2, True, [])
    assert (old["number"], old["current"]) == (1, False)
    assert old["changes"] == ["First message", "Speaking voice"]
    assert "config" not in old and old["saved_at"].endswith("+00:00")
    one = server.get("/api/agents/a1/versions/1").json()
    assert one["config"]["greeting"] == "Hello"
    assert one["changes"] == old["changes"]


def test_the_first_save_after_an_upgrade_keeps_the_old_config(server):
    folder = api.config.AGENTS_DIR
    folder.mkdir()
    (folder / "a1.json").write_text(json.dumps(CFG))
    assert _list(server) == []
    _save(server, instructions="Be brief.")
    assert [v["number"] for v in _list(server)] == [2, 1]
    old = server.get("/api/agents/a1/versions/1").json()
    assert old["config"] == CFG
    assert old["changes"] == ["Instructions (the prompt)"]


def test_going_back_is_itself_a_version(server):
    _save(server)
    _save(server, instructions="Broken")
    r = server.post("/api/agents/a1/versions/1/restore")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["version"] == 3 and body["config"]["instructions"] == "Be kind."
    # The same checks a save runs: this one has no OpenAI key.
    assert any("OpenAI API key" in p for p in body["problems"])
    assert api.config.load_saved_agent("a1")["instructions"] == "Be kind."
    assert api.config.active_agent()["instructions"] == "Be kind."
    newest = _list(server)[0]
    assert newest["current"] and newest["note"] == "Went back to version 1"
    # Nothing to undo: no new version, and the note stays where it was.
    assert server.post("/api/agents/a1/versions/3/restore").json()["version"] == 3
    assert len(_list(server)) == 3


def test_going_back_does_not_change_which_agent_is_active(server):
    _save(server)
    _save(server, name="Mia 2")
    _save(server, id="b1", name="Other")
    assert server.post("/api/agents/a1/versions/1/restore").status_code == 200
    assert api.config.active_agent()["id"] == "b1"
    assert api.config.load_saved_agent("a1")["name"] == "Mia"


def test_an_import_and_a_connector_change_are_versions_too(server):
    _save(server)
    r = server.post("/api/agents/import?replace=1", files={
        "file": ("a.zip", _zip(CFG | {"name": "Pushed"}), "application/zip")})
    assert r.status_code == 200, r.text
    api.config.save_agent(CFG | {"name": "Pushed", "connectors": [
        {"connection_id": "conn-1", "allowed_tools": ["find_slots"]}]})
    api._detach_everywhere("conn-1")
    assert [v["changes"] for v in _list(server)] == [
        [], ["Connectors"], [], ["Agent name"]]


def test_no_secret_reaches_a_version_and_going_back_keeps_the_live_one(server):
    def local(model, password):
        return {"api_key": f"sk-{password}", "vllm": {
            "llm_url": f"https://me:{password}@gpu.example/v1", "llm_model": model}}

    _save(server, local=local("one", "old-pw"), llm={"max_response_tokens": 150})
    _save(server, local=local("two", "new-pw"))
    stored = "".join(p.read_text() for p in
                     (api.config.AGENTS_DIR / "versions").rglob("[0-9]*.json"))
    assert "old-pw" not in stored and "new-pw" not in stored
    assert "https://gpu.example/v1" in stored and "max_response_tokens" in stored
    cfg = server.post("/api/agents/a1/versions/1/restore").json()["config"]
    assert cfg["local"] == local("one", "new-pw")


def test_a_note_can_be_set_and_removed(server):
    _save(server)
    url = "/api/agents/a1/versions/1"
    assert server.patch(url, json={"note": " Before the sale "}).json() == {
        "number": 1, "note": "Before the sale"}
    assert _list(server)[0]["note"] == "Before the sale"
    assert server.patch(url, json={"note": "x" * 201}).status_code == 422
    server.patch(url, json={"note": ""})
    assert _list(server)[0]["note"] == ""


def test_only_the_latest_are_kept_and_numbers_are_never_reused(server, monkeypatch):
    monkeypatch.setattr(versions, "KEEP", 3)
    for i in range(5):
        _save(server, greeting=f"Hello {i}")
    assert [v["number"] for v in _list(server)] == [5, 4, 3]
    # The one that is dropped to make room can still be the one gone back to.
    assert server.post("/api/agents/a1/versions/3/restore").json()["version"] == 6
    assert api.config.load_saved_agent("a1")["greeting"] == "Hello 2"


def test_deleting_an_agent_deletes_its_versions(server):
    _save(server)
    _save(server, name="Mia 2")
    _save(server, id="b1")
    assert api.config.delete_saved_agent("a1")
    assert not (api.config.AGENTS_DIR / "versions" / "a1").exists()
    assert server.get("/api/agents/a1/versions").status_code == 404
    assert len(_list(server, "b1")) == 1
    # A new agent under the same id starts its own history.
    _save(server)
    assert [v["number"] for v in _list(server)] == [1]


@pytest.mark.parametrize("path", [
    "ghost/versions", "ghost/versions/1", "a1/versions/9", "a1/versions/-1",
    "..%2Fkeys/versions",
])
def test_an_unknown_agent_or_version_is_a_404(server, path):
    _save(server)
    assert server.get(f"/api/agents/{path}").status_code == 404
    if "versions/" in path:
        assert server.patch(f"/api/agents/{path}", json={"note": "x"}).status_code == 404
        assert server.post(f"/api/agents/{path}/restore").status_code == 404


def test_a_history_that_cannot_be_written_does_not_stop_a_save(server, monkeypatch):
    def full(*_a):
        raise OSError("disk full")

    monkeypatch.setattr(versions, "_write", full)
    assert _save(server)["saved"] is True
    assert api.config.load_saved_agent("a1")["name"] == "Mia"
    assert _list(server) == []


def test_an_unreadable_version_is_skipped(server):
    _save(server)
    _save(server, name="Mia 2")
    (api.config.AGENTS_DIR / "versions" / "a1" / "1.json").write_text("{")
    assert [v["number"] for v in _list(server)] == [2]


@pytest.mark.parametrize("old,new,names", [
    ({}, {"greeting": "", "tts": {}, "connectors": []}, []),
    ({"rag": {"top_k": 5}}, {"rag": {"top_k": 8, "ocr": "auto"}}, ["Knowledge base"]),
    ({"llm": {"max_response_tokens": 0}}, {}, ["Brain (language model)"]),
    ({"evals": {"judges": []}}, {}, ["Evaluation"]),
    ({"tools": {"travel": True}}, {"tools": {"travel": False, "my_desk": True}},
     ["Flights", "My desk tools"]),
    ({"business": {"tone": "warm"}}, {"business": {"website": "https://a.co"}},
     ["Website", "Business details"]),
    ({"new_thing": 1}, {"name": "Mia"}, ["Agent name", "New thing"]),
])
def test_differences_are_named_as_on_the_edit_screen(old, new, names):
    assert versions.changes(old, new) == names


def test_the_backup_model_and_call_results_have_names():
    new = {"llm": {"backup": {"provider": "gemini"}},
           "call_results": {"enabled": True, "url": "https://crm.example.com/"}}
    assert versions.changes({}, new) == [
        "Backup language model", "Call results sent to your own system"]
