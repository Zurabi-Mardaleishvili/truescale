"""The SSRF guard for the headless browser: a small forward proxy Chromium must use.

Playwright's route interception sees only the first request of a redirect
chain, and Chromium resolves host names itself after any check we make
(DNS rebinding). So every browser connection goes through this proxy:
- CONNECT host:443 (HTTPS, WebSockets): resolve with `resolve_public`, connect
  to a checked address, then pipe bytes. TLS stays end to end between
  Chromium and the store, so the store sees a normal browser.
- GET http://host/... (plain HTTP): the same check, then the request is sent
  to the checked address in origin form.
Only ports 80 and 443 are allowed. Everything else gets a 403 from the proxy.

It runs on the browser loop (app/tools/browser.py) and listens on 127.0.0.1 only.
"""

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Collection
from urllib.parse import urlsplit

from app.safety.ssrf import BlockedURL, IPAddress, resolve_public

log = logging.getLogger(__name__)

Resolve = Callable[[str, int], Awaitable[list[IPAddress]]]

ALLOWED_PORTS = frozenset({80, 443})
MAX_HEAD_BYTES = 16 * 1024
CONNECT_TIMEOUT_S = 10.0
CHUNK = 64 * 1024
REFUSED_HEADER = "X-Truescale-Proxy-Refused"  # marks the proxy's own 403, so it isn't taken for the store's
HOP_HEADERS = frozenset({"proxy-connection", "proxy-authorization", "connection", "keep-alive"})


class ProxyRefused(Exception):
    """The proxy won't open this connection (blocked host or port, bad request)."""


def parse_head(head: bytes) -> tuple[str, str, list[tuple[str, str]]]:
    """'GET http://a/b HTTP/1.1\\r\\nHost: a\\r\\n...' → ('GET', 'http://a/b', [('Host', 'a'), ...])."""
    lines = head.decode("latin-1").split("\r\n")
    parts = lines[0].split(" ")
    if len(parts) != 3 or not parts[2].startswith("HTTP/"):
        raise ProxyRefused("malformed request line")
    headers = []
    for line in lines[1:]:
        if not line:
            continue
        name, sep, value = line.partition(":")
        if not sep:
            raise ProxyRefused("malformed header")
        headers.append((name.strip(), value.strip()))
    return parts[0], parts[1], headers


def connect_target(target: str) -> tuple[str, int]:
    """'shop.ge:443' → ('shop.ge', 443); '[2001:db8::1]:443' → ('2001:db8::1', 443)."""
    host, sep, port = target.rpartition(":")
    if not sep or not port.isdigit():
        raise ProxyRefused("CONNECT needs host:port")
    return host.strip("[]"), int(port)


def http_target(url: str) -> tuple[str, int, str]:
    """'http://shop.ge/p?x=1' → ('shop.ge', 80, '/p?x=1')."""
    parts = urlsplit(url)
    if parts.scheme != "http" or not parts.hostname:
        raise ProxyRefused("only absolute http:// URLs are proxied without CONNECT")
    path = parts.path or "/"
    return parts.hostname, parts.port or 80, path + (f"?{parts.query}" if parts.query else "")


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(CHUNK):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, OSError):
        pass
    finally:
        with contextlib.suppress(Exception):
            writer.close()


class GuardedProxy:
    def __init__(self, resolve: Resolve = resolve_public, allowed_ports: Collection[int] = ALLOWED_PORTS) -> None:
        self._resolve = resolve
        self._ports = frozenset(allowed_ports)
        self._server: asyncio.Server | None = None
        self.refused: list[str] = []  # "host:port (reason)", for tests and the log

    @property
    def url(self) -> str:
        assert self._server is not None, "start() first"
        host, port = self._server.sockets[0].getsockname()[:2]
        return f"http://{host}:{port}"

    async def start(self) -> str:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        return self.url

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._server.wait_closed(), 2)
            self._server = None

    async def _open(self, host: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        if port not in self._ports:
            raise ProxyRefused(f"port {port} is not allowed")
        try:
            ips = await self._resolve(host, port)
        except BlockedURL as exc:
            raise ProxyRefused(str(exc)) from None
        last: Exception | None = None
        for ip in ips:  # connect to an address that was checked: no second DNS lookup
            try:
                return await asyncio.wait_for(asyncio.open_connection(str(ip), port), CONNECT_TIMEOUT_S)
            except (OSError, TimeoutError) as exc:
                last = exc
        raise ConnectionError(f"could not connect to {host}:{port}: {last!r}")

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        upstream: asyncio.StreamWriter | None = None
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            if len(head) > MAX_HEAD_BYTES:
                raise ProxyRefused("request head too large")
            method, target, headers = parse_head(head[:-4])
            if method == "CONNECT":
                host, port = connect_target(target)
                up_reader, upstream = await self._open(host, port)
                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            else:
                host, port, path = http_target(target)
                up_reader, upstream = await self._open(host, port)
                kept = [(n, v) for n, v in headers if n.lower() not in HOP_HEADERS]
                lines = [f"{method} {path} HTTP/1.1", *(f"{n}: {v}" for n, v in kept), "Connection: close"]
                upstream.write(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
            await writer.drain()
            await asyncio.gather(_pipe(reader, upstream), _pipe(up_reader, writer))
        except ProxyRefused as exc:
            self.refused.append(f"{exc}")
            log.info("browser proxy refused a connection: %s", exc)
            with contextlib.suppress(Exception):
                writer.write(
                    b"HTTP/1.1 403 Forbidden\r\n" + REFUSED_HEADER.encode() + b": 1\r\n"
                    b"Content-Length: 0\r\nConnection: close\r\n\r\n"
                )
                await writer.drain()
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError, OSError) as exc:
            log.debug("browser proxy connection ended: %r", exc)
            with contextlib.suppress(Exception):
                writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        finally:
            for w in (writer, upstream):
                if w is not None:
                    with contextlib.suppress(Exception):
                        w.close()
