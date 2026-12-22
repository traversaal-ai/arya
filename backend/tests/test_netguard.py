"""A server-side fetch of a typed URL must not reach the server's own
network, directly, through a redirect, or through a name that points there."""

import asyncio
import contextlib
import socket

import httpx
import pytest

import netguard
import website


@pytest.mark.parametrize("address", [
    "127.0.0.1", "10.0.0.5", "172.16.1.1", "192.168.1.1", "169.254.169.254",
    "0.0.0.0", "100.64.0.1", "224.0.0.1", "::1", "fe80::1", "fd00:ec2::254",
    "fc00::1", "::ffff:127.0.0.1", "::ffff:169.254.169.254", "64:ff9b::a9fe:a9fe",
    "2002:7f00:1::", "::", "::127.0.0.1", "::10.0.0.5", "64:ff9b:1::7f00:1",
    "64:ff9b:1::808:808", "168.63.129.16", "::ffff:168.63.129.16",
])
def test_private_addresses_are_not_public(address):
    assert not netguard.allowed(address, public_only=True)


def test_public_addresses_pass():
    for address in ("8.8.8.8", "2606:4700:4700::1111"):
        assert netguard.allowed(address, public_only=True)


def test_a_model_server_may_be_private_but_metadata_never():
    for address in ("127.0.0.1", "192.168.1.20", "::1", "172.17.0.1"):
        assert netguard.allowed(address, public_only=False)
    for address in ("169.254.169.254", "::ffff:169.254.169.254", "fd00:ec2::254",
                    "100.100.100.200", "fe80::1", "168.63.129.16",
                    "::169.254.169.254", "64:ff9b:1::a9fe:a9fe"):
        assert not netguard.allowed(address, public_only=False)


@contextlib.asynccontextmanager
async def _server(reply: bytes):
    """One canned HTTP reply on localhost; records what it was asked."""
    seen = []

    async def handle(reader, writer):
        seen.append(await reader.readuntil(b"\r\n\r\n"))
        writer.write(reply)
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    try:
        yield server.sockets[0].getsockname()[1], seen
    finally:
        server.close()


PAGE = b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\n\r\n<p>secret</p>"


async def test_the_website_fetch_never_reaches_this_machine():
    async with _server(PAGE) as (port, seen):
        for host in ("127.0.0.1", "localhost", "2130706433"):
            r = await website.fetch_website_text(f"http://{host}:{port}/")
            assert r["ok"] is False
    assert seen == []


async def test_a_redirect_into_the_network_is_refused(monkeypatch):
    """The first hop is let through, as a public site would be; the page
    then redirects to a private address."""
    real = netguard.allowed
    monkeypatch.setattr(netguard, "allowed", lambda a, public_only: (
        a == "127.0.0.1" or real(a, public_only)))
    hop = (b"HTTP/1.1 302 Found\r\nLocation: http://169.254.169.254/latest/\r\n"
           b"Content-Length: 0\r\nConnection: close\r\n\r\n")
    async with _server(hop) as (port, seen):
        r = await website.fetch_website_text(f"http://127.0.0.1:{port}/")
    assert len(seen) == 1
    assert r == {"ok": False, "error": "that address is not a public website"}


async def test_the_connection_goes_to_the_address_that_was_checked(monkeypatch):
    """A name that resolves differently on a second lookup gains nothing,
    because there is no second lookup; the site still sees its own name."""
    lookups = []

    async with _server(PAGE) as (port, seen):
        async def getaddrinfo(host, port_, **_kw):
            lookups.append(host)
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port_))]

        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", getaddrinfo)
        async with httpx.AsyncClient(transport=netguard.local_transport()) as client:
            r = await client.get(f"http://model.example:{port}/x")
    assert r.status_code == 200 and str(r.url).startswith("http://model.example")
    assert lookups == ["model.example"]
    assert f"host: model.example:{port}".encode() in seen[0].lower()


async def test_one_private_address_among_public_ones_is_enough_to_refuse(monkeypatch):
    async def getaddrinfo(host, port, **_kw):
        return [(2, 1, 6, "", (a, port)) for a in ("8.8.8.8", "10.0.0.1")]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", getaddrinfo)
    async with httpx.AsyncClient(transport=netguard.public_transport()) as client:
        with pytest.raises(netguard.BlockedAddressError):
            await client.get("http://mixed.example/")
