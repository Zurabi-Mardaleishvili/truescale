"""SSRF guard for user-supplied URLs (plan section 11, step 2).

Two layers:
1. `check_url` rejects anything that isn't a plain http(s) URL.
2. `GuardedNetworkBackend` sits under httpx. When httpx opens a connection,
   it resolves the hostname itself, rejects the host if *any* address is
   internal, and connects to one of the addresses it checked. No second DNS
   lookup happens, so DNS rebinding can't swap in a private address after the
   check. TLS still verifies the certificate against the original hostname.
"""

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

import httpcore
import httpx

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
Resolver = Callable[[str, int], Awaitable[list[IPAddress]]]

ALLOWED_SCHEMES = frozenset({"http", "https"})

# Metadata endpoints are already non-global; listed so the intent is explicit.
METADATA_ADDRESSES = frozenset(
    ipaddress.ip_address(a)
    for a in (
        "169.254.169.254",  # AWS, GCP, Azure, DigitalOcean, Oracle
        "169.254.170.2",  # AWS ECS task metadata
        "100.100.100.200",  # Alibaba Cloud
        "fd00:ec2::254",  # AWS IPv6
    )
)


class BlockedURL(Exception):
    """The URL or the address it resolves to isn't allowed."""


def _embedded_ipv4(ip: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    """The IPv4 address hidden in an IPv4-mapped, 6to4 or Teredo IPv6 address."""
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    if ip.sixtofour is not None:
        return ip.sixtofour
    if ip.teredo is not None:
        return ip.teredo[1]
    return None


def is_blocked_ip(ip: IPAddress) -> bool:
    """True for every address that isn't a normal public unicast address."""
    if isinstance(ip, ipaddress.IPv6Address):
        embedded = _embedded_ipv4(ip)
        if embedded is not None and is_blocked_ip(embedded):
            return True
    return (
        ip in METADATA_ADDRESSES
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global  # also covers 100.64/10 (CGNAT) and documentation ranges
    )


def check_url(url: httpx.URL) -> None:
    """Reject non-http(s) schemes, missing hosts and embedded credentials."""
    if url.scheme not in ALLOWED_SCHEMES:
        raise BlockedURL(f"Only http and https URLs are allowed, not {url.scheme or 'none'!r}.")
    if not url.host:
        raise BlockedURL("The URL has no host.")
    if "%" in url.host:  # httpx percent-encodes invalid hostnames instead of rejecting them
        raise BlockedURL("The URL's host name is not valid.")
    if url.userinfo:
        raise BlockedURL("URLs with a username or password are not allowed.")


def _parse_ip_literal(host: str) -> IPAddress | None:
    try:
        return ipaddress.ip_address(host.strip("[]").split("%")[0])
    except ValueError:
        return None


async def system_resolver(host: str, port: int) -> list[IPAddress]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [ipaddress.ip_address(str(info[4][0]).split("%")[0]) for info in infos]


def _unique(ips: Iterable[IPAddress]) -> list[IPAddress]:
    return list(dict.fromkeys(ips))


async def resolve_public(host: str, port: int, resolver: Resolver = system_resolver) -> list[IPAddress]:
    """Resolve `host` and return its addresses, or raise if any of them is internal."""
    literal = _parse_ip_literal(host)
    try:
        ips = [literal] if literal is not None else _unique(await resolver(host, port))
    except OSError:
        raise BlockedURL(f"Could not resolve {host!r}.") from None
    if not ips:
        raise BlockedURL(f"Could not resolve {host!r}.")
    blocked = [ip for ip in ips if is_blocked_ip(ip)]
    if blocked:
        raise BlockedURL(f"{host!r} resolves to a non-public address ({blocked[0]}).")
    return ips


class GuardedNetworkBackend(httpcore.AsyncNetworkBackend):
    """Resolves and checks every host itself, then connects to a checked IP."""

    def __init__(
        self,
        resolver: Resolver = system_resolver,
        inner: httpcore.AsyncNetworkBackend | None = None,
    ) -> None:
        self._resolver = resolver
        self._inner = inner or httpcore.AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        ips = await resolve_public(host, port, self._resolver)
        last_error: Exception | None = None
        for ip in ips:
            try:
                return await self._inner.connect_tcp(
                    str(ip), port, timeout=timeout,
                    local_address=local_address, socket_options=socket_options,
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                last_error = exc
        assert last_error is not None
        raise last_error

    async def connect_unix_socket(self, *args: Any, **kwargs: Any) -> httpcore.AsyncNetworkStream:
        raise BlockedURL("Unix sockets are not allowed.")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class GuardedTransport(httpx.AsyncHTTPTransport):
    """httpx's normal transport, but every connection goes through the guard."""

    def __init__(self, backend: GuardedNetworkBackend) -> None:
        # trust_env=False: never route through proxies from environment variables.
        super().__init__(trust_env=False, retries=0)
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=httpx.create_ssl_context(trust_env=False),
            max_connections=10,
            network_backend=backend,
        )
