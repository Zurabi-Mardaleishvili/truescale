"""Real headless Chromium against a local test server (slow-ish: a few seconds in total).

"shop.test" is mapped to the local server through the proxy's resolver; every
other host goes through the real SSRF check, so 127.0.0.1 itself is blocked.
The server records every path it serves: /secret must never be reached.
"""

import asyncio
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.safety.browser_proxy import GuardedProxy
from app.safety.ssrf import BlockedURL, resolve_public
from app.tools.browser import BrowserLoop, Renderer, RenderError, early_block_reason

PRODUCT = """<html><head><title>Desk</title></head><body>
<h1>Oak desk</h1>
<div id="app">loading…</div>
<button id="spec-tab" onclick="document.getElementById('specs').style.display='block'">Specifications</button>
<div id="specs" style="display:none">Width: 120 cm<br>Height: 75 cm</div>
<details><summary>Dimensions</summary>Depth: 60 cm</details>
<a id="away" href="/elsewhere">Size guide</a>
<img src="/photo.jpg">
<script>
  document.getElementById('app').textContent = 'Rendered by JavaScript';
  fetch('http://127.0.0.1:{port}/secret').catch(() => {{}});
  fetch('/api/stock').then(r => r.text()).then(t => {{
    const p = document.createElement('p'); p.textContent = t; document.body.appendChild(p);
  }});
</script>
</body></html>"""


class Site(BaseHTTPRequestHandler):
    hits: list[str] = []

    def log_message(self, *args) -> None:  # keep test output quiet
        pass

    def do_GET(self) -> None:
        Site.hits.append(self.path)
        port = self.server.server_address[1]
        if self.path == "/product":
            body = PRODUCT.replace("{port}", str(port)).replace("{{", "{").replace("}}", "}").encode()
            self._send(200, body, "text/html; charset=utf-8")
        elif self.path == "/api/stock":
            self._send(200, b"In stock: 3", "text/plain")
        elif self.path == "/to-internal":
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{port}/secret")
            self.end_headers()
        elif self.path == "/forbidden":
            self._send(403, b"<html><body>Access denied</body></html>", "text/html")
        else:
            self._send(200, b"<html><body>other page</body></html>", "text/html")

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="module")
def site():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1]
    server.shutdown()


@pytest.fixture(scope="module")
def harness(site):
    async def resolve(host, port):
        if host == "shop.test":
            return [__import__("ipaddress").ip_address("127.0.0.1")]
        return await resolve_public(host, port)

    proxy = GuardedProxy(resolve=resolve, allowed_ports={site, 80, 443})
    renderer = Renderer(proxy)
    loop = BrowserLoop()

    def render(url, network_idle_s=5.0):
        return asyncio.run(loop.run(lambda: renderer.render(url, network_idle_s)), loop_factory=asyncio.SelectorEventLoop)

    yield render, proxy, site
    asyncio.run(loop.run(renderer.close), loop_factory=asyncio.SelectorEventLoop)
    loop.stop()


@pytest.fixture(autouse=True)
def clear_hits():
    Site.hits.clear()


def test_renders_javascript_and_expands_specification_tabs(harness):
    render, _, port = harness
    result = render(f"http://shop.test:{port}/product")
    assert result.status == 200
    assert "Rendered by JavaScript" in result.text
    assert "In stock: 3" in result.text  # a same-site XHR went through the proxy
    assert "Width: 120 cm" in result.text  # the hidden tab was clicked open
    assert "Depth: 60 cm" in result.text  # <details> opened
    assert result.expanded >= 2
    assert "Rendered by JavaScript" in result.html


def test_internal_addresses_and_side_trips_never_reach_the_server(harness):
    render, _, port = harness
    render(f"http://shop.test:{port}/product")
    assert "/secret" not in Site.hits  # fetch() to 127.0.0.1 blocked by the route check
    assert "/photo.jpg" not in Site.hits  # images are skipped
    assert "/elsewhere" not in Site.hits  # "Size guide" is clicked (it says "size"), but leaving the page is blocked


def test_redirect_to_an_internal_address_is_blocked_by_the_proxy(harness):
    """Route interception never sees redirect hops: the proxy has to stop this one."""
    render, proxy, port = harness
    with pytest.raises(RenderError):
        render(f"http://shop.test:{port}/to-internal")
    assert "/secret" not in Site.hits
    assert any("127.0.0.1" in reason for reason in proxy.refused)


def test_direct_internal_url_is_refused_before_the_browser_starts(harness):
    render, _, port = harness
    for url in (f"http://127.0.0.1:{port}/secret", "http://localhost/", "file:///C:/Windows/win.ini", "http://[::1]/"):
        with pytest.raises(RenderError, match="blocked"):
            render(url)
    assert Site.hits == []


def test_ports_other_than_80_and_443_are_refused(harness):
    render, proxy, _ = harness
    with pytest.raises(RenderError):
        render("http://shop.test:8765/product")
    assert any("port 8765" in reason for reason in proxy.refused)


def test_403_page_is_returned_with_its_status(harness):
    render, _, port = harness
    result = render(f"http://shop.test:{port}/forbidden")
    assert result.status == 403
    assert "Access denied" in result.text


def test_early_block_reason():
    assert early_block_reason("https://shop.ge/p") is None
    assert early_block_reason("http://10.0.0.5/admin") == "internal address 10.0.0.5"
    assert early_block_reason("http://user@127.0.0.1:8765/") == "internal address 127.0.0.1"
    assert early_block_reason("http://[fe80::1]/") == "internal address fe80::1"
    assert early_block_reason("http://api.localhost/") == "localhost"
    assert early_block_reason("ftp://shop.ge/") == "scheme 'ftp'"
    assert early_block_reason("data:text/html,hi") is not None


def test_proxy_refuses_internal_hosts_directly():
    async def main():
        proxy = GuardedProxy()
        url = await proxy.start()
        host, port = url.removeprefix("http://").split(":")
        reader, writer = await asyncio.open_connection(host, int(port))
        writer.write(b"CONNECT 169.254.169.254:443 HTTP/1.1\r\nHost: 169.254.169.254:443\r\n\r\n")
        await writer.drain()
        answer = await reader.read(100)
        writer.close()
        await proxy.close()
        return answer

    answer = asyncio.run(main(), loop_factory=asyncio.SelectorEventLoop)
    assert answer.startswith(b"HTTP/1.1 403")


def test_blocked_resolution_raises():
    with pytest.raises(BlockedURL):
        asyncio.run(resolve_public("127.0.0.1", 443), loop_factory=asyncio.SelectorEventLoop)
