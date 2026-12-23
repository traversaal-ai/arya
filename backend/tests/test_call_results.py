"""The signed message that tells a company's own system how a call ended."""

import datetime
import hashlib
import hmac
import json
import uuid

import httpx
import pytest

import call_results
import config

KEYS = {"openai": "sk-test", "call_results_secret": "shh"}
URL = "https://crm.example.com/arya"
CID = uuid.UUID(int=7)
START = datetime.datetime(2026, 12, 23, 9, 0, tzinfo=datetime.UTC)


def _cfg(url=URL, **own):
    return {"id": "desk", "name": "Desk", "provider": "openai",
            "call_results": {"enabled": True, "url": url, **own}}


class _Pool:
    def __init__(self, gone=False, deployment=None, **meta):
        self.row = None if gone else {
            "started_at": START, "ended_at": START + datetime.timedelta(seconds=95),
            "deployment_id": deployment,
            "metadata": json.dumps({"ended_reason": "user_ended", **meta})}
        self.saved = None

    async def fetchrow(self, sql, cid):
        return self.row

    async def fetch(self, sql, cid):
        return [{"role": "user", "created_at": START,
                 "content": "my card number is 4111 1111 1111 1111"}]

    async def execute(self, sql, cid, patch):
        self.saved = json.loads(patch)["call_result"]


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(call_results, "RETRY_WAITS_S", (0, 0))


async def _deliver(cfg, pool, *answers, keys=KEYS):
    """Deliver to a receiver that gives these answers in turn."""
    seen, left = [], list(answers or [200])

    def receive(request):
        seen.append(request)
        answer = left.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer, headers={"location": "https://evil.example/"})

    await call_results.deliver(cfg, keys, pool, CID,
                               transport=httpx.MockTransport(receive))
    return seen


async def test_nothing_is_sent_unless_the_owner_turns_it_on():
    pool = _Pool()
    assert await _deliver({"id": "desk"}, pool) == []
    assert await _deliver(_cfg(enabled=False), pool) == []
    assert pool.saved is None


async def test_the_result_is_signed_and_says_how_the_call_ended():
    pool = _Pool(deployment=uuid.UUID(int=1))
    (req,) = await _deliver(_cfg(), pool)
    body = json.loads(req.content)
    assert body["event"] == "call.ended" and body["conversation_id"] == str(CID)
    assert (body["duration_s"], body["ended_reason"]) == (95, "user_ended")
    assert body["channel"] == "voice" and body["test_call"] is False
    assert "transcript" not in body
    signed = req.headers["x-arya-timestamp"].encode() + b"." + req.content
    assert req.headers["x-arya-signature"] == (
        "sha256=" + hmac.new(b"shh", signed, hashlib.sha256).hexdigest())
    assert b"shh" not in req.content
    assert pool.saved == {"ok": True, "tries": 1, "status": 200}


async def test_a_call_from_the_builder_is_marked_as_a_test():
    (req,) = await _deliver(_cfg(), _Pool())
    assert json.loads(req.content)["test_call"] is True
    (req,) = await _deliver(_cfg(), _Pool(channel="whatsapp"))
    assert json.loads(req.content)["test_call"] is False


async def test_the_transcript_goes_only_when_asked_and_with_the_card_masked():
    (req,) = await _deliver(_cfg(transcript=True), _Pool())
    (line,) = json.loads(req.content)["transcript"]
    assert "4111 1111" not in line["text"] and line["text"].startswith("my card")


async def test_a_busy_receiver_is_tried_again_with_the_same_delivery_id():
    pool = _Pool()
    seen = await _deliver(_cfg(), pool, 503, httpx.ConnectError("down"), 200)
    assert {r.headers["x-arya-delivery"] for r in seen} == {str(CID)}
    assert pool.saved == {"ok": True, "tries": 3, "status": 200}


@pytest.mark.parametrize("answer", [302, 401, 404])
async def test_a_refusal_or_a_redirect_is_not_repeated_or_followed(answer):
    pool = _Pool()
    assert len(await _deliver(_cfg(), pool, answer)) == 1
    assert pool.saved == {"ok": False, "tries": 1, "status": answer}


async def test_a_receiver_that_stays_down_is_recorded_and_never_raises():
    pool = _Pool()
    assert len(await _deliver(_cfg(), pool, 500, 500, 500)) == 3
    assert pool.saved["ok"] is False


async def test_a_deleted_conversation_sends_nothing():
    pool = _Pool(gone=True)
    assert await _deliver(_cfg(), pool) == [] and pool.saved is None


async def test_the_cloud_metadata_address_is_never_reached():
    pool = _Pool()
    await call_results.deliver(_cfg("http://169.254.169.254/latest"), KEYS, pool, CID)
    assert pool.saved["error"] == "address not allowed"


@pytest.mark.parametrize("url,keys,said", [
    ("", KEYS, "missing or not valid"),
    ("ftp://crm.example.com", KEYS, "missing or not valid"),
    ("https://crm.example.com:port/", KEYS, "missing or not valid"),
    ("http://crm.example.com/arya", KEYS, "https://"),
    ("https://user:pw@crm.example.com/", KEYS, "password"),
    (URL, {"openai": "sk-test"}, "signing secret"),
])
async def test_a_setting_that_cannot_work_is_reported_and_sends_nothing(url, keys, said):
    pool = _Pool()
    assert any(said in p for p in config.validate(_cfg(url), keys))
    assert await _deliver(_cfg(url), pool, keys=keys) == []
    assert pool.saved["tries"] == 0


@pytest.mark.parametrize("url", ["http://localhost:9000/x", "http://crm:9000/x",
                                 "http://10.0.0.4/x", "http://crm.internal/x", URL])
def test_plain_http_is_fine_inside_the_companys_own_network(url):
    assert call_results.problem(_cfg(url), KEYS) is None
