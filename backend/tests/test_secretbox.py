"""Stored credentials are encrypted with ARYA_SECRET_KEY, values saved
before that still open, and a wrong key is an error instead of an empty
store that the next save would overwrite."""

import json

import pytest
from fastapi import HTTPException

import api
import config
import connectors
import secretbox


@pytest.fixture
def key(monkeypatch, tmp_path):
    monkeypatch.setenv("ARYA_SECRET_KEY", "k1")
    monkeypatch.setattr(config, "KEYS_PATH", tmp_path / "keys.json")
    for var in config.KEY_ENV_VARS.values():
        monkeypatch.delenv(var, raising=False)
    return tmp_path / "keys.json"


def test_provider_keys_are_not_readable_on_disk(key):
    config.save_keys({"openai": "sk-live-1234567890"})
    assert "sk-live" not in key.read_text()
    assert config.load_keys() == {"openai": "sk-live-1234567890"}
    config.save_keys({"groq": "gsk_x"})
    assert set(config.load_keys()) == {"openai", "groq"}
    config.save_keys({"openai": ""})
    assert config.load_keys() == {"groq": "gsk_x"}


def test_an_env_key_is_never_copied_into_the_file(key, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env")
    assert config.save_keys({"groq": "g"}) == {"groq": "g", "openai": "sk-env"}
    monkeypatch.delenv("OPENAI_API_KEY")
    assert config.load_keys() == {"groq": "g"}


def test_an_old_plaintext_file_opens_and_is_sealed_once(key):
    key.write_text(json.dumps({"openai": "sk-old"}))
    assert config.load_keys() == {"openai": "sk-old"}
    assert secretbox.seal_file(key) is True
    assert "sk-old" not in key.read_text()
    assert secretbox.seal_file(key) is False
    assert config.load_keys() == {"openai": "sk-old"}


def test_a_lost_key_is_loud_and_loses_nothing(key, monkeypatch):
    config.save_keys({"openai": "sk-old"})
    before = key.read_text()
    for other in ("k2", ""):
        monkeypatch.setenv("ARYA_SECRET_KEY", other)
        for action in (config.load_keys, lambda: config.save_keys({"groq": "g"}),
                       lambda: secretbox.seal_file(key)):
            with pytest.raises(secretbox.SecretKeyError, match="ARYA_SECRET_KEY"):
                action()
    assert key.read_text() == before


def test_without_a_key_values_stay_plaintext(key, monkeypatch):
    monkeypatch.delenv("ARYA_SECRET_KEY")
    config.save_keys({"openai": "sk"})
    assert json.loads(key.read_text()) == {"openai": "sk"}
    assert json.loads(secretbox.to_column({"a": 1})) == {"a": 1}


def test_a_column_round_trips_old_and_new(key, monkeypatch):
    stored = secretbox.to_column({"dsn": "postgres://u:pw@h/d"})
    assert "pw" not in stored
    json.loads(stored)  # a JSON string, so it binds to a JSONB column
    assert secretbox.from_column(stored) == {"dsn": "postgres://u:pw@h/d"}
    assert secretbox.from_column('{"token": "old"}') == {"token": "old"}
    assert secretbox.from_column(None) is None and secretbox.to_column(None) is None
    row = {"name": "db", "secret": stored, "config": "{}", "tools": "[]"}
    assert connectors.row_to_dict(row)["secret"]["dsn"].startswith("postgres://")
    monkeypatch.setenv("ARYA_SECRET_KEY", "other")
    assert connectors.row_to_dict(row)["secret"] is None  # signed out, not a crash


def test_only_the_last_four_characters_are_shown():
    assert config.mask_secret("sk-abcdefghijklmnop") == "…mnop"
    assert config.mask_secret("short") == "…"
    assert config.mask_secret("") == ""


class _Pool:
    def __init__(self, row):
        self.row, self.writes = row, []

    async def fetchrow(self, _sql, *_a):
        return self.row

    async def fetch(self, _sql, *_a):
        return [self.row]

    async def execute(self, sql, *args):
        self.writes.append((sql, args))


@pytest.fixture
def saved(key, monkeypatch):
    row = {
        "id": "conn-1", "type": "generic_mcp", "name": "CRM",
        "url": "https://crm.example/mcp", "transport": "streamable_http",
        "status": "connected", "error": None, "config": "{}", "tools": "[]",
        "secret": secretbox.to_column({"token": "tok"}),
    }
    pool, sent = _Pool(row), []

    async def get_pool(_dsn):
        return pool

    async def probe(url, _transport, headers, _entry):
        sent.append((url, headers))
        return []

    monkeypatch.setattr(api.db, "get_pool", get_pool)
    monkeypatch.setattr(connectors, "probe", probe)
    monkeypatch.setattr(api, "_connection_out", lambda r: r)
    return pool, sent


async def test_a_saved_token_never_goes_to_a_new_address(saved):
    pool, sent = saved
    with pytest.raises(HTTPException) as e:
        await api.patch_connection(
            "conn-1", api.ConnectionPatch(url="https://evil.example/mcp"))
    assert e.value.status_code == 400 and sent == [] and pool.writes == []
    await api.patch_connection("conn-1", api.ConnectionPatch(
        url="https://new.example/mcp", credential="new-tok"))
    assert sent[0][0] == "https://new.example/mcp"
    assert "new-tok" in str(sent[0][1])


async def test_a_rename_leaves_the_stored_secret_alone(saved):
    pool, _ = saved
    await api.patch_connection("conn-1", api.ConnectionPatch(name="CRM 2"))
    sql, args = pool.writes[0]
    assert "CASE WHEN $10" in sql and args[9] is False


async def test_old_rows_are_sealed_at_startup(key):
    pool = _Pool({"id": "c", "secret": '{"token": "plain"}'})
    assert await secretbox.seal_table(pool, "connections") == 1
    _sql, args = pool.writes[0]
    assert "plain" not in args[1] and secretbox.from_column(args[1]) == {"token": "plain"}


# ── channels ─────────────────────────────────────────────────────────────


class ChannelPool:
    def __init__(self, secret):
        self.row = {"id": "ch1", "deployment_id": "d1", "agent_id": None, "type": "whatsapp",
                    "status": "active", "config": '{"phone_number_id": "1"}', "secret": secret,
                    "created_at": None, "updated_at": None, "last_event_at": None}

    async def fetchrow(self, *_a):
        return self.row

    async def fetch(self, *_a):
        return [self.row]

    async def execute(self, sql, _id, status, cfg, secret):
        assert "COALESCE($4::jsonb, secret)" in sql
        self.row |= {"status": status, "config": cfg, "secret": secret or self.row["secret"]}


@pytest.fixture
def lost(key, monkeypatch):
    """A channel saved with another key than the one in use."""
    pool = ChannelPool(secretbox.to_column({"access_token": "old", "app_secret": "s"}))
    monkeypatch.setenv("ARYA_SECRET_KEY", "k2")

    async def get_pool(_dsn):
        return pool

    monkeypatch.setattr(api, "_dsn", lambda: "x")
    monkeypatch.setattr(api.db, "get_pool", get_pool)
    monkeypatch.setattr(api, "_webhook_url", lambda _r: "u")
    return pool


async def test_a_channel_that_cannot_be_read_is_signed_out_not_an_error(lost):
    listed = (await api.list_channels("a1", None))["channels"]
    assert listed[0]["signed_out"] is True and not listed[0]["verify_token"]
    with pytest.raises(HTTPException) as e:
        api._channel_client(lost.row)
    assert e.value.status_code == 409 and "ARYA_SECRET_KEY" in e.value.detail


async def test_saving_a_signed_out_channel_keeps_what_the_old_key_can_open(lost, monkeypatch):
    before = lost.row["secret"]
    out = await api.patch_channel("ch1", api.ChannelPatch(idle_minutes=20), None)
    assert out["idle_minutes"] == 20 and lost.row["secret"] == before
    with pytest.raises(HTTPException) as e:
        await api.patch_channel("ch1", api.ChannelPatch(access_token="new"), None)
    assert e.value.status_code == 409 and lost.row["secret"] == before

    async def probe(client, **_kw):
        return {}

    async def link(*_a):
        pass

    monkeypatch.setattr(api, "_probe_number", probe)
    monkeypatch.setattr(api, "_link_account", link)
    out = await api.patch_channel(
        "ch1", api.ChannelPatch(access_token="new", app_secret="s2"), None)
    assert out["signed_out"] is False and out["verify_token"]
    assert secretbox.from_column(lost.row["secret"])["access_token"] == "new"


def test_the_message_says_what_else_to_enter_again():
    assert "WhatsApp" in str(secretbox.SecretKeyError())
