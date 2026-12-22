"""An imported agent is held to the same limits as an uploaded one, and
never replaces an agent that is already here unless told to."""

import io
import json
import types
import zipfile

import pytest
from fastapi.testclient import TestClient

import api


def _zip(cfg, docs=(), manifest=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("agent.json", cfg if isinstance(cfg, str) else json.dumps(cfg))
        for name, blob in docs:
            zf.writestr(f"docs/{name}", blob)
        zf.writestr("manifest.json", json.dumps(
            manifest or {"docs": [{"filename": n} for n, _ in docs]}))
    return buf.getvalue()


@pytest.fixture
def server(monkeypatch, tmp_path):
    state = types.SimpleNamespace(rows=[], inserted=[], stored=[], agents=tmp_path)

    class Pool:
        async def fetch(self, _sql, *_a):
            return state.rows

        async def execute(self, _sql, *a):
            state.inserted.append(a[1])

    async def get_pool(_dsn):
        return Pool()

    monkeypatch.setenv("ARYA_ADMIN_TOKEN", "t")
    monkeypatch.setattr(api.config, "AGENTS_DIR", tmp_path)
    monkeypatch.setattr(api.config, "load_keys", lambda: {})
    monkeypatch.setattr(api.db, "get_pool", get_pool)
    monkeypatch.setattr(api.minio, "put_object",
                        lambda _b, key, *_a, **_k: state.stored.append(key))
    client = TestClient(api.app, headers={"X-Arya-Admin-Token": "t"})

    def send(data, query=""):
        return client.post(f"/api/agents/import{query}",
                           files={"file": ("a.zip", data, "application/zip")})

    state.send = send
    state.nothing_saved = lambda: not (
        list(tmp_path.glob("*.json")) or state.inserted or state.stored)
    return state


def test_a_new_agent_and_its_documents_arrive(server):
    r = server.send(_zip({"id": "a1", "name": "New"}, [("menu.pdf", b"x")]))
    assert r.status_code == 200, r.text
    assert (r.json()["replaced"], r.json()["docs_ingesting"]) == (False, 1)
    assert server.inserted == ["menu.pdf"]
    assert api.config.load_saved_agent("a1")["name"] == "New"


def test_a_live_agent_is_only_replaced_on_request(server):
    atts = [{"connection_id": "conn-mine"}]
    api.config.save_agent({"id": "a1", "name": "Live", "connectors": atts})
    data = _zip({"id": "a1", "name": "Other"})
    r = server.send(data)
    assert r.status_code == 409 and "replace=1" in r.text
    assert api.config.load_saved_agent("a1")["name"] == "Live"
    r = server.send(data, "?replace=1")
    assert r.status_code == 200 and r.json()["replaced"] is True
    after = api.config.load_saved_agent("a1")
    assert after["name"] == "Other" and after["connectors"] == atts


@pytest.mark.parametrize("docs,status", [
    ([(f"{i}.pdf", b"x") for i in range(6)], 400),        # too many
    ([("big.pdf", b"\0" * (20 * 1024 * 1024 + 1))], 413),  # small zip, big file
    ([("run.exe", b"x")], 400),
])
def test_document_limits_apply_before_anything_is_saved(server, docs, status):
    r = server.send(_zip({"id": "a1"}, docs))
    assert r.status_code == status, r.text
    assert server.nothing_saved()


def test_documents_already_here_count(server):
    server.rows = [{"filename": f"{i}.pdf", "status": "ready"} for i in range(4)]
    r = server.send(_zip({"id": "a1"}, [("4.pdf", b"x"), ("5.pdf", b"x")]))
    assert r.status_code == 400 and server.nothing_saved()
    r = server.send(_zip({"id": "a1"}, [("0.pdf", b"x"), ("4.pdf", b"x")]))
    assert r.status_code == 200
    assert (r.json()["docs_ingesting"], r.json()["docs_skipped"]) == (1, 1)


@pytest.mark.parametrize("cfg", [
    {"id": "../../keys"}, {"id": "a/b"}, {"id": ""}, {"id": 7}, {"id": "a\n"},
    {}, "[]", "not json",
])
def test_a_bad_id_or_file_is_refused(server, cfg):
    assert server.send(_zip(cfg)).status_code == 400
    assert server.nothing_saved()


def test_a_document_name_cannot_be_a_path(server):
    r = server.send(_zip({"id": "a1"}, [("../x.pdf", b"x")]))
    assert r.status_code == 400 and server.nothing_saved()


def test_a_huge_config_is_refused_before_it_is_unpacked(server):
    r = server.send(_zip('{"id": "a1", "x": "' + "0" * 3_000_000 + '"}'))
    assert r.status_code == 400 and server.nothing_saved()
