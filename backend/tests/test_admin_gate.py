"""The admin lock: every builder route is closed without ARYA_ADMIN_TOKEN,
the token never has to live in the browser, and a cookie alone cannot be
used from another site to change anything."""

import re

import pytest
from fastapi.testclient import TestClient

import admin_auth
import api

TOKEN = "t0ken-for-tests"
# Anything a stranger may call. A new route here is a decision, not a slip.
OPEN_ROUTES = {
    "/api/health", "/api/admin/login", "/api/admin/logout",
    "/api/connections/oauth/callback",
    "/api/artifacts/{artifact_id}", "/api/artifacts/{artifact_id}/pdf",
}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("ARYA_ADMIN_TOKEN", TOKEN)
    monkeypatch.setattr(api, "_login_limiter", api._SlidingLimiter(10))
    monkeypatch.setattr(api.config, "load_keys", lambda: {})
    return TestClient(api.app, base_url="http://arya.test")


def _login(client):
    r = client.post("/api/admin/login", json={"token": TOKEN})
    assert r.status_code == 200, r.text
    return r


def test_every_builder_route_refuses_a_stranger(client):
    seen = 0
    for path, methods in api.app.openapi()["paths"].items():
        if path in OPEN_ROUTES or path.startswith(("/api/public/", "/embed/")):
            continue
        for method in methods:
            r = client.request(method, re.sub(r"\{.*?\}", "x", path))
            assert r.status_code == 401, (method, path, r.status_code)
            seen += 1
    assert seen > 50


def test_no_token_configured_means_closed_not_open(client, monkeypatch):
    for value in ("", "   ", "<openssl rand -hex 24>"):
        monkeypatch.setenv("ARYA_ADMIN_TOKEN", value)
        assert client.get("/api/setup/status").status_code == 503
        # An empty guess must not match an empty token.
        r = client.get("/api/setup/status", headers={"X-Arya-Admin-Token": value})
        assert r.status_code == 503
        assert client.post("/api/admin/login", json={"token": value}).status_code == 401


async def test_the_app_refuses_to_start_without_a_token(monkeypatch):
    monkeypatch.delenv("ARYA_ADMIN_TOKEN", raising=False)
    with pytest.raises(RuntimeError, match="init.sh"):
        async with api.lifespan(api.app):
            pass


def test_the_header_and_bearer_still_work_for_scripts(client):
    assert client.get("/api/setup/status",
                      headers={"X-Arya-Admin-Token": TOKEN}).status_code == 200
    assert client.get("/api/setup/status",
                      headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200
    assert client.get("/api/setup/status",
                      headers={"X-Arya-Admin-Token": "wrong"}).status_code == 401
    # Non-ASCII once raised inside compare_digest and became a 500.
    assert client.get("/api/setup/status",
                      headers={"X-Arya-Admin-Token": b"\xc3\xa9"}).status_code == 401


def test_signing_in_sets_a_cookie_no_script_can_read(client):
    set_cookie = _login(client).headers["set-cookie"].lower()
    assert "httponly" in set_cookie and "samesite=strict" in set_cookie
    assert TOKEN not in set_cookie
    assert client.get("/api/setup/status").status_code == 200
    client.post("/api/admin/logout")
    assert client.get("/api/setup/status").status_code == 401


def test_the_cookie_is_https_only_behind_tls(client):
    r = client.post("/api/admin/login", json={"token": TOKEN},
                    headers={"X-Forwarded-Proto": "https"})
    assert "secure" in r.headers["set-cookie"].lower()


def test_a_cookie_alone_cannot_change_state_from_another_site(client):
    _login(client)
    path = "/api/engines"
    body = {"name": "x"}  # invalid on purpose: 422 proves the gate let it by
    for bad in ({}, {"Origin": "https://evil.example"},
                {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"},
                {"Origin": "http://arya.test:5500"}):
        assert client.post(path, json=body, headers=bad).status_code == 403, bad
    for good in ({"Sec-Fetch-Site": "same-origin"}, {"Origin": "http://arya.test"}):
        assert client.post(path, json=body, headers=good).status_code == 422, good


def test_a_session_expires_and_dies_with_the_token(monkeypatch):
    monkeypatch.setenv("ARYA_ADMIN_TOKEN", TOKEN)
    value = admin_auth.mint_session(now=1000)
    assert admin_auth.session_valid(value, now=1001)
    assert not admin_auth.session_valid(value, now=1001 + admin_auth.SESSION_TTL_S)
    expires, sig = value.split(".")
    assert not admin_auth.session_valid(f"{int(expires) + 9999}.{sig}", now=1001)
    for junk in ("", ".", "abc", "9999999999.", "²." + sig):
        assert not admin_auth.session_valid(junk, now=1001)
    monkeypatch.setenv("ARYA_ADMIN_TOKEN", "rotated")
    assert not admin_auth.session_valid(value, now=1001)


def test_guessing_the_token_is_rate_limited(client):
    codes = [client.post("/api/admin/login", json={"token": f"g{i}"}).status_code
             for i in range(12)]
    assert codes[:10] == [401] * 10 and codes[10:] == [429, 429]


def test_api_docs_are_not_public(client):
    for path in ("/docs", "/redoc", "/openapi.json"):
        r = client.get(path)
        assert r.status_code == 404 or "swagger" not in r.text.lower()
        assert "/api/setup/keys" not in r.text
    assert client.get("/api/openapi.json").status_code == 401
    r = client.get("/api/openapi.json", headers={"X-Arya-Admin-Token": TOKEN})
    assert "/api/setup/keys" in r.json()["paths"]


def test_health_says_nothing_about_the_lock(client):
    assert client.get("/api/health").json() == {"ok": True}
