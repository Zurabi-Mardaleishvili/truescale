"""SSRF guard and safe_fetch, with mocked DNS and HTTP: no real network."""

import asyncio
import ipaddress

import httpcore
import pytest

from app.safety.ssrf import BlockedURL, GuardedNetworkBackend, GuardedTransport, is_blocked_ip
from app.tools import safe_fetch as sf

PUBLIC_IP = "93.184.215.14"


def http_response(status: int = 200, headers: dict[str, str] | None = None, body: bytes = b"") -> bytes:
    lines = [f"HTTP/1.1 {status} X", f"Content-Length: {len(body)}"]
    lines += [f"{k}: {v}" for k, v in (headers or {}).items()]
    return ("\r\n".join(lines) + "\r\n\r\n").encode() + body


class FakeNet(httpcore.AsyncNetworkBackend):
    """Records which IPs were connected to; serves one canned response per connection."""

    def __init__(self, responses: list[bytes]) -> None:
        self.responses = list(responses)
        self.connected: list[str] = []

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        self.connected.append(host)
        return await httpcore.AsyncMockBackend([self.responses.pop(0)]).connect_tcp(host, port)

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


def dns(table: dict[str, list[str]]):
    calls: list[str] = []

    async def resolve(host: str, port: int):
        calls.append(host)
        if host not in table:
            raise OSError("NXDOMAIN")
        return [ipaddress.ip_address(ip) for ip in table[host]]

    resolve.calls = calls  # type: ignore[attr-defined]
    return resolve


def fetch(url: str, table: dict[str, list[str]], responses: list[bytes]):
    net = FakeNet(responses)
    resolver = dns(table)

    async def main():
        client = sf.make_client(backend=GuardedNetworkBackend(resolver, inner=net))
        async with client:
            return await sf.safe_fetch(url, client=client)

    return asyncio.run(main()), net, resolver


def fetch_blocked(url: str, table: dict[str, list[str]], responses: list[bytes] | None = None) -> FakeNet:
    net = FakeNet(responses or [])
    resolver = dns(table)

    async def main():
        client = sf.make_client(backend=GuardedNetworkBackend(resolver, inner=net))
        async with client:
            await sf.safe_fetch(url, client=client)

    with pytest.raises(BlockedURL):
        asyncio.run(main())
    net.dns_calls = resolver.calls  # type: ignore[attr-defined]
    return net


# --- addresses ---------------------------------------------------------------


@pytest.mark.parametrize("ip", [
    "127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.100.100.200",
    "100.64.0.1", "0.0.0.0", "224.0.0.1", "240.0.0.1", "255.255.255.255",
    "::1", "::", "fe80::1", "fc00::1", "fd00:ec2::254", "ff02::1",
    "::ffff:127.0.0.1", "::ffff:10.0.0.1", "2002:7f00:1::",  # mapped / 6to4 wrapping internal IPv4
])
def test_internal_addresses_are_blocked(ip):
    assert is_blocked_ip(ipaddress.ip_address(ip))


@pytest.mark.parametrize("ip", [PUBLIC_IP, "8.8.8.8", "2606:4700:4700::1111"])
def test_public_addresses_are_allowed(ip):
    assert not is_blocked_ip(ipaddress.ip_address(ip))


# --- URLs --------------------------------------------------------------------


@pytest.mark.parametrize("url", [
    "http://localhost/", "http://127.0.0.1/", "http://10.0.0.8/admin",
    "http://169.254.169.254/latest/meta-data/", "http://[::1]:8765/health",
    "http://2130706433/",  # 127.0.0.1 as a decimal number
])
def test_internal_hosts_are_blocked_before_connecting(url):
    net = fetch_blocked(url, {"localhost": ["127.0.0.1"], "2130706433": ["127.0.0.1"]})
    assert net.connected == []


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://shop.test/", "gopher://shop.test/", "http://user:pw@shop.test/"])
def test_bad_schemes_and_credentials_are_blocked(url):
    fetch_blocked(url, {"shop.test": [PUBLIC_IP]})


def test_host_with_any_private_address_is_blocked():
    net = fetch_blocked("http://mixed.test/", {"mixed.test": [PUBLIC_IP, "10.0.0.1"]})
    assert net.connected == []


def test_unresolvable_host_is_blocked():
    fetch_blocked("http://nowhere.test/", {})


def test_redirect_to_private_ip_is_blocked():
    redirect = http_response(302, {"Location": "http://10.0.0.5/internal"})
    net = fetch_blocked("http://shop.test/p", {"shop.test": [PUBLIC_IP]}, [redirect])
    assert net.connected == [PUBLIC_IP]  # the private hop never got a connection


def test_redirect_to_hostname_resolving_to_metadata_is_blocked():
    redirect = http_response(301, {"Location": "https://evil.test/"})
    fetch_blocked("http://shop.test/p", {"shop.test": [PUBLIC_IP], "evil.test": ["169.254.169.254"]}, [redirect])


def test_connects_to_the_validated_ip_not_the_hostname():
    # DNS rebinding: the guard resolves once and connects to that exact IP,
    # so a second lookup returning 127.0.0.1 can never be used.
    result, net, resolver = fetch(
        "http://shop.test/p", {"shop.test": [PUBLIC_IP]}, [http_response(200, body=b"<html>ok</html>")]
    )
    assert net.connected == [PUBLIC_IP]
    assert resolver.calls == ["shop.test"]
    assert result.status == 200


def test_transport_uses_the_guarded_backend():
    # Guards against an httpx upgrade silently bypassing the backend.
    backend = GuardedNetworkBackend()
    transport = GuardedTransport(backend)
    assert transport._pool._network_backend is backend


# --- fetching ----------------------------------------------------------------


def test_follows_public_redirects_and_returns_final_page():
    pages = [
        http_response(301, {"Location": "/new"}),
        http_response(302, {"Location": "https://cdn.test/final"}),
        http_response(200, {"Content-Type": "text/html; charset=utf-8"}, "<h1>მაგიდა</h1>".encode()),
    ]
    result, net, _ = fetch("http://Shop.test/old", {"shop.test": [PUBLIC_IP], "cdn.test": ["8.8.8.8"]}, pages)
    assert result.url == "https://cdn.test/final"
    assert result.redirects == ["http://shop.test/old", "http://shop.test/new"]
    assert result.html == "<h1>მაგიდა</h1>"
    assert result.headers["content-type"].startswith("text/html")
    assert net.connected == [PUBLIC_IP, PUBLIC_IP, "8.8.8.8"]


def test_too_many_redirects():
    loop = [http_response(302, {"Location": f"/r{i}"}) for i in range(sf.MAX_REDIRECTS + 1)]
    with pytest.raises(sf.FetchError, match="redirects"):
        fetch("http://shop.test/", {"shop.test": [PUBLIC_IP]}, loop)


def test_error_status_is_returned_not_raised():
    result, _, _ = fetch("http://shop.test/", {"shop.test": [PUBLIC_IP]}, [http_response(403, body=b"blocked")])
    assert result.status == 403


def test_body_over_limit_is_rejected(monkeypatch):
    monkeypatch.setattr(sf, "MAX_BYTES", 10)
    with pytest.raises(sf.FetchError, match="larger"):
        fetch("http://shop.test/", {"shop.test": [PUBLIC_IP]}, [http_response(200, body=b"x" * 11)])


def test_sends_browser_headers():
    assert "Mozilla/5.0" in sf.DEFAULT_HEADERS["User-Agent"]
    assert sf.DEFAULT_HEADERS["Accept-Language"] == "ka,en;q=0.8,ru;q=0.6"


def test_charset_from_meta_tag():
    body = '<meta charset="windows-1251"><p>Стол</p>'.encode("windows-1251")
    assert "Стол" in sf.decode_html(body, "text/html")


def test_unparseable_url_is_a_fetch_error():
    with pytest.raises(sf.FetchError):
        asyncio.run(sf.safe_fetch("http://[::1"))


@pytest.mark.parametrize("url", ["http://[bad/", "http://exa mple.com/", "http:///nohost", "not a url"])
def test_malformed_hosts_are_blocked_without_dns(url):
    net = fetch_blocked(url, {})
    assert net.dns_calls == []
    assert net.connected == []


# --- binary fetch (product photos) --------------------------------------------


def fetch_bytes(url: str, table: dict[str, list[str]], responses: list[bytes], max_bytes: int = 1024):
    net = FakeNet(responses)

    async def main():
        client = sf.make_client(backend=GuardedNetworkBackend(dns(table), inner=net))
        async with client:
            return await sf.safe_fetch_bytes(url, client, max_bytes)

    return asyncio.run(main())


def test_fetch_bytes_keeps_the_body_as_bytes():
    png = b"\x89PNG\r\n\x1a\n" + bytes(range(40))
    result = fetch_bytes(
        "https://cdn.test/a.png", {"cdn.test": [PUBLIC_IP]},
        [http_response(200, {"Content-Type": "image/png; foo=bar"}, png)],
    )
    assert result.body == png
    assert result.content_type == "image/png"
    assert result.status == 200


def test_fetch_bytes_refuses_http():
    with pytest.raises(sf.FetchError, match="https"):
        fetch_bytes("http://cdn.test/a.png", {"cdn.test": [PUBLIC_IP]}, [])


def test_fetch_bytes_refuses_a_redirect_to_http():
    with pytest.raises(sf.FetchError, match="https"):
        fetch_bytes(
            "https://cdn.test/a.png", {"cdn.test": [PUBLIC_IP]},
            [http_response(302, {"Location": "http://cdn.test/b.png"})],
        )


def test_fetch_bytes_applies_its_own_cap():
    with pytest.raises(sf.FetchError, match="larger than"):
        fetch_bytes(
            "https://cdn.test/a.png", {"cdn.test": [PUBLIC_IP]},
            [http_response(200, {"Content-Type": "image/png"}, b"x" * 3 * 1024 * 1024)],
            max_bytes=2 * 1024 * 1024,
        )


def test_fetch_bytes_blocks_private_addresses():
    with pytest.raises(BlockedURL):
        fetch_bytes("https://cdn.test/a.png", {"cdn.test": ["10.0.0.5"]}, [])
