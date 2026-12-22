"""Where the server may connect when a person typed the address.

A URL fetched by the server is fetched from INSIDE the network, so without
a check "fetch this website" also reads the cloud provider's credentials
page, a router, or Arya's own unlocked services.

  public_transport()   for anything meant to be a public site (the
                       business website). Public addresses only.
  local_transport()    for the model server check, where a private address
                       is normal. Refuses only the cloud metadata and
                       link-local addresses.

The check runs inside the transport, on the resolved address, and the
connection goes to that same address. So it covers every redirect hop, and
a name that resolves to something else a moment later gains nothing.
"""

import asyncio
import ipaddress
import socket

import httpx

# Metadata and platform services that sit outside the link-local ranges.
_METADATA = {
    ipaddress.ip_address("fd00:ec2::254"),    # AWS over IPv6
    ipaddress.ip_address("100.100.100.200"),  # Alibaba Cloud
    ipaddress.ip_address("168.63.129.16"),    # Azure, a public-looking address
}
# IPv6 ranges whose last 32 bits are an IPv4 address.
_EMBEDS_IPV4 = (
    ipaddress.ip_network("64:ff9b::/96"),   # NAT64
    ipaddress.ip_network("::/96"),          # IPv4-compatible, deprecated
)
# NAT64 for private use: where it leads is the operator's network, and the
# position of the IPv4 address inside it is not fixed.
_NAT64_LOCAL = ipaddress.ip_network("64:ff9b:1::/48")


class BlockedAddressError(httpx.ConnectError):
    """The address is one this request may not reach."""


def _unwrap(ip):
    """The IPv4 address an IPv6 one really leads to, where there is one."""
    if ip.version == 6:
        if ip.ipv4_mapped:
            return ip.ipv4_mapped
        if ip.sixtofour:
            return ip.sixtofour
        if any(ip in net for net in _EMBEDS_IPV4) and int(ip) > 1:  # not :: or ::1
            return ipaddress.ip_address(int(ip) & 0xFFFFFFFF)
    return ip


def allowed(address: str, public_only: bool) -> bool:
    ip = _unwrap(ipaddress.ip_address(address.split("%", 1)[0]))
    if ip.is_link_local or ip.is_multicast or ip in _METADATA:
        return False
    if ip.version == 6 and ip in _NAT64_LOCAL:
        return False
    return ip.is_global if public_only else True


class _GuardedTransport(httpx.AsyncBaseTransport):
    def __init__(self, public_only: bool) -> None:
        self._public_only = public_only
        # No keep-alive: connections are pooled by address, and two sites
        # behind one address must not share a TLS session.
        self._inner = httpx.AsyncHTTPTransport(
            limits=httpx.Limits(max_keepalive_connections=0)
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        try:
            found = await asyncio.get_running_loop().getaddrinfo(
                host, request.url.port or 0, type=socket.SOCK_STREAM
            )
        except (OSError, UnicodeError) as e:
            raise httpx.ConnectError(f"cannot resolve {host}: {e}", request=request)
        addresses = list(dict.fromkeys(info[4][0] for info in found))
        # All of them, not any: a name that mixes public and private
        # addresses is exactly what an attack looks like.
        if not addresses or not all(allowed(a, self._public_only) for a in addresses):
            raise BlockedAddressError(
                f"{host} is not an address Arya may connect to", request=request
            )
        error: httpx.TransportError | None = None
        for address in addresses:
            pinned = httpx.Request(
                request.method, request.url.copy_with(host=address),
                headers=request.headers, stream=request.stream,
                extensions={**request.extensions, "sni_hostname": host},
            )
            try:
                return await self._inner.handle_async_request(pinned)
            except (httpx.ConnectError, httpx.ConnectTimeout) as e:
                error = e  # e.g. ::1 before 127.0.0.1; nothing was sent yet
        raise error

    async def aclose(self) -> None:
        await self._inner.aclose()


def public_transport() -> httpx.AsyncBaseTransport:
    return _GuardedTransport(public_only=True)


def local_transport() -> httpx.AsyncBaseTransport:
    return _GuardedTransport(public_only=False)
