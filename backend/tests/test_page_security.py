"""Headers on every page, who may embed a published agent, and itinerary
links that expire and load nothing from outside."""

import base64
import datetime
import hashlib
import json
import re
import uuid

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

import api
import itinerary_html

NOW = datetime.datetime.now(datetime.timezone.utc)


class _Pool:
    def __init__(self, row):
        self.row = row

    async def fetchrow(self, _sql, *_a):
        return self.row


@pytest.fixture
def serve(monkeypatch):
    def use(row):
        async def get_pool(_dsn):
            return _Pool(row)
        monkeypatch.setattr(api.db, "get_pool", get_pool)
        return TestClient(api.app)
    return use


def _origin_request(origin):
    return Request({
        "type": "http", "method": "GET", "path": "/", "query_string": b"",
        "client": ("203.0.113.9", 1), "headers": [
            (b"x-arya-key", b"pk_" + b"a" * 24), (b"host", b"engine.example"),
            *([(b"origin", origin.encode())] if origin else [])],
    })


@pytest.mark.parametrize("listed,origin,ok", [
    ([], "https://any-site.example", False),
    ([], "null", False),
    ([], "http://localhost:5500", True),
    ([], "http://localhost.evil.example", False),
    ([], "https://engine.example", True),
    ([], None, True),
    (["https://shop.example"], "https://shop.example", True),
    (["https://shop.example"], "https://other.example", False),
    ([], "http://[", False),
    (["https://shop.example"], "http://localhost:5500", False),
])
async def test_which_sites_may_use_a_key(serve, listed, origin, ok):
    serve({"status": "active", "allowed_origins": json.dumps(listed)})
    if ok:
        assert await api._resolve_pk(_origin_request(origin))
    else:
        with pytest.raises(HTTPException) as e:
            await api._resolve_pk(_origin_request(origin))
        assert e.value.status_code == 403


@pytest.mark.parametrize("listed,ancestors", [
    ([], "'self' http://localhost:* http://127.0.0.1:*"),
    (["https://shop.example"], "'self' https://shop.example"),
])
def test_the_widget_page_is_only_framed_by_listed_sites(
        serve, monkeypatch, tmp_path, listed, ancestors):
    page = tmp_path / "frontend" / "dist" / "widget" / "widget.html"
    page.parent.mkdir(parents=True)
    page.write_text("<p>widget</p>")
    monkeypatch.setattr(api.config, "BACKEND_DIR", tmp_path / "backend")
    client = serve({"status": "active", "allowed_origins": json.dumps(listed)})
    r = client.get("/embed/pk_" + "a" * 24)
    assert r.headers["content-security-policy"] == f"frame-ancestors {ancestors}"
    assert r.headers["x-content-type-options"] == "nosniff"


def test_a_revoked_agent_says_so_inside_a_customers_page(serve):
    """Under the default policy a visitor saw the browser's own "refused to
    connect" in place of the sentence."""
    r = serve(None).get("/embed/pk_" + "a" * 24)
    assert r.status_code == 404 and "unavailable" in r.text
    policy = r.headers["content-security-policy"]
    assert "frame-ancestors *" in policy and "default-src 'none'" in policy


def test_the_builder_policy_allows_its_own_inline_script_only(monkeypatch, tmp_path):
    index = tmp_path / "frontend" / "dist" / "index.html"
    index.parent.mkdir(parents=True)
    index.write_text("<head><script>theme()</script></head>")
    monkeypatch.setattr(api.config, "BACKEND_DIR", tmp_path / "backend")
    policy = api._page_csp()
    digest = base64.b64encode(hashlib.sha256(b"theme()").digest()).decode()
    script = re.search(r"script-src ([^;]*)", policy).group(1)
    assert script == f"'self' 'sha256-{digest}'"
    assert "frame-ancestors 'self'" in policy and "object-src 'none'" in policy


OLD_PAGE = (
    '<head><!--fonts-start-->\n<link href="https://fonts.googleapis.com/x">\n'
    '<!--fonts-end--></head><a id="pdfLink" class="primary" href="#">PDF</a>')


def test_an_itinerary_page_loads_nothing_from_outside(serve):
    aid = uuid.uuid4()
    client = serve({"kind": "itinerary", "title": "t", "html": OLD_PAGE, "updated_at": NOW})
    r = client.get(f"/api/artifacts/{aid}")
    assert r.status_code == 200 and "googleapis" not in r.text
    assert f'href="/api/artifacts/{aid}/pdf"' in r.text
    policy = r.headers["content-security-policy"]
    assert "default-src 'none'" in policy and "script-src" not in policy
    page = itinerary_html.render({"day_plan": [{
        "date": "2027-01-05", "label": "Day 1", "title": "Day 1", "slots": [
            {"time": "09:00", "activity": "Bad", "url": "javascript:alert(1)"},
            {"time": "10:00", "activity": "Good", "url": "https://maps.example/?a=1&b=2"},
        ]}]})
    assert "<script" not in page and "googleapis" not in page
    assert "javascript:" not in page and "https://maps.example/?a=1&amp;b=2" in page
    assert 'id="pdfLink" class="primary" href="#"' in page  # what the route fills in


def test_an_itinerary_link_expires(serve, monkeypatch):
    old = NOW - datetime.timedelta(days=181)
    client = serve({"kind": "itinerary", "title": "t", "html": OLD_PAGE, "updated_at": old})
    url = f"/api/artifacts/{uuid.uuid4()}"
    assert client.get(url).status_code == 410
    assert client.get(url + "/pdf").status_code == 410
    monkeypatch.setattr(api, "ITINERARY_LINK_DAYS", 0)
    assert client.get(url).status_code == 200
