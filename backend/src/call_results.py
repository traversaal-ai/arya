"""Tell the company's own system how a call ended.

When a conversation closes, one signed POST goes to the address in
`call_results.url`. Off by default, set per agent:

  "call_results": {"enabled": true, "url": "https://…", "transcript": false}

The transcript travels only when the owner asks for it, with card and account
numbers masked. The signing secret is a stored key (`call_results_secret`),
never part of the agent's config, so an exported agent does not carry it.

The receiver checks X-Arya-Signature: "sha256=" + HMAC-SHA256(secret,
timestamp + "." + raw body), with X-Arya-Timestamp to refuse old requests.
X-Arya-Delivery is the conversation id and stays the same on a retry, so a
result that arrives twice can be told apart from two calls.

Nothing here may break a call: every failure is logged and written to the
conversation's metadata, never raised.
"""

import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import time
import urllib.parse

import httpx

import netguard
import redact

logger = logging.getLogger("call_results")

TIMEOUT_S = 5.0
# Waits before the second and third try. Well inside the worker's shutdown time.
RETRY_WAITS_S = (1.0, 3.0)


def _inside(host: str) -> bool:
    """A name or address on the company's own network, where http is normal."""
    try:
        return not ipaddress.ip_address(host).is_global
    except ValueError:
        return host == "localhost" or "." not in host or host.endswith(
            (".local", ".internal", ".lan"))


def problem(cfg: dict, keys: dict) -> str | None:
    """Why results cannot be sent for this agent, or None."""
    own = cfg.get("call_results") or {}
    if not own.get("enabled"):
        return None
    try:
        url = urllib.parse.urlsplit((own.get("url") or "").strip())
        host = url.hostname or ""
        url.port  # raises on a port that is not a number
    except ValueError:
        host = ""
    if not host or url.scheme not in ("http", "https"):
        return "Call results are on but the web address is missing or not valid."
    if url.username or url.password:
        return "The web address for call results must not contain a password."
    if url.scheme == "http" and not _inside(host):
        return ("The web address for call results must start with https://,"
                " unless it is on your own network.")
    if not keys.get("call_results_secret"):
        return "Call results are on but the signing secret is missing."
    return None


def sign(secret: str, timestamp: str, body: bytes) -> str:
    mac = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256)
    return "sha256=" + mac.hexdigest()


async def _payload(pool, cfg: dict, conversation_id) -> dict | None:
    row = await pool.fetchrow(
        "SELECT started_at, ended_at, deployment_id, metadata"
        " FROM conversations WHERE id = $1", conversation_id)
    if row is None:
        return None  # deleted while the call was closing
    meta = json.loads(row["metadata"] or "{}")
    start, end = row["started_at"], row["ended_at"]
    channel = meta.get("channel")
    out = {
        "event": "call.ended",
        "conversation_id": str(conversation_id),
        "agent_id": cfg.get("id"),
        "agent_name": cfg.get("name"),
        "channel": channel or "voice",
        # A call the owner made from the builder, so it can be left out of
        # the company's real numbers.
        "test_call": not (channel or row["deployment_id"]),
        "started_at": start.isoformat() if start else None,
        "ended_at": end.isoformat() if end else None,
        "duration_s": round((end - start).total_seconds()) if start and end else None,
        "ended_reason": meta.get("ended_reason"),
    }
    if (cfg.get("call_results") or {}).get("transcript"):
        out["transcript"] = [
            {"role": m["role"], "text": redact.scrub(m["content"] or ""),
             "at": m["created_at"].isoformat() if m["created_at"] else None}
            for m in await pool.fetch(
                "SELECT role, content, created_at FROM messages"
                " WHERE conversation_id = $1 ORDER BY id", conversation_id)
        ]
    return out


async def _post(url: str, secret: str, payload: dict, transport) -> dict:
    body = json.dumps(payload, ensure_ascii=False).encode()
    result: dict = {}
    # Redirects are not followed: the signed body goes where the owner said.
    async with httpx.AsyncClient(
        transport=transport or netguard.local_transport(), timeout=TIMEOUT_S
    ) as client:
        for tries, wait in enumerate((0, *RETRY_WAITS_S), 1):
            await asyncio.sleep(wait)
            stamp = str(int(time.time()))
            try:
                r = await client.post(url, content=body, headers={
                    "Content-Type": "application/json",
                    "User-Agent": "Arya",
                    "X-Arya-Delivery": payload["conversation_id"],
                    "X-Arya-Timestamp": stamp,
                    "X-Arya-Signature": sign(secret, stamp, body),
                })
            except netguard.BlockedAddressError:
                return {"ok": False, "tries": tries, "error": "address not allowed"}
            except httpx.HTTPError as e:
                result = {"ok": False, "tries": tries, "error": type(e).__name__}
                continue
            result = {"ok": r.is_success, "tries": tries, "status": r.status_code}
            # Any other 4xx, or a redirect, gives the same answer next time.
            if r.is_success or not (r.status_code >= 500 or r.status_code in (408, 429)):
                return result
    return result


async def deliver(cfg: dict, keys: dict, pool, conversation_id, *, transport=None) -> None:
    """Send the result of one finished conversation, if this agent wants it."""
    if not (cfg.get("call_results") or {}).get("enabled"):
        return
    why = problem(cfg, keys)
    try:
        if why:
            result = {"ok": False, "tries": 0, "error": why}
        else:
            payload = await _payload(pool, cfg, conversation_id)
            if payload is None:
                return
            result = await _post(cfg["call_results"]["url"].strip(),
                                 keys["call_results_secret"], payload, transport)
        (logger.info if result["ok"] else logger.warning)(f"call result: {result}")
        await pool.execute(
            "UPDATE conversations SET metadata ="
            " COALESCE(metadata, '{}'::jsonb) || $2::jsonb WHERE id = $1",
            conversation_id, json.dumps({"call_result": result}))
    except Exception as e:
        logger.warning(f"call result not sent: {type(e).__name__}: {e}")
