"""A template id names a file that ships in the templates folder and nothing
else. It used to be joined onto a path, so "../../data/keys" read the stored
provider keys back out through the API."""

import json

import pytest
from fastapi.testclient import TestClient

import api
import config


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("ARYA_ADMIN_TOKEN", "t")
    templates = tmp_path / "agents" / "templates"
    templates.mkdir(parents=True)
    (templates / "_base.json").write_text(json.dumps({"id": "custom"}))
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "keys.json").write_text(json.dumps({"openai": "sk-secret"}))
    monkeypatch.setattr(config, "TEMPLATES_DIR", templates)
    return TestClient(api.app, headers={"X-Arya-Admin-Token": "t"}), tmp_path


def test_a_path_is_not_a_template(client):
    http, tmp_path = client
    names = ["../../data/keys", "..\\..\\data\\keys", str(tmp_path / "data" / "keys"),
             "./_base", "../templates/_base", "", ".", "..", "_base.json", "_base\x00"]
    for name in names:
        assert config.load_template(name) is None, name
    for url in ("..%2F..%2Fdata%2Fkeys", "%2e%2e%2f%2e%2e%2fdata%2fkeys"):
        r = http.get(f"/api/agents/templates/{url}")
        assert r.status_code == 404 and "sk-secret" not in r.text
    r = http.put("/api/agents/active", json={"template_id": "../../data/keys"},
                 headers={"X-Arya-Admin-Token": "t"})
    assert r.status_code == 404 and "sk-secret" not in r.text


def test_every_shipped_template_still_loads():
    stems = [p.stem for p in config.TEMPLATES_DIR.glob("*.json")]
    assert "_base" in stems and len(stems) > 5
    for stem in stems:
        assert config.load_template(stem), stem
