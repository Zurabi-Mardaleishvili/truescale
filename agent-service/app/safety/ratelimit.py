"""Per-client rate limits with slowapi (plan section 3.8).

In production the backend runs in Docker on AWS behind Caddy, the only way
in (port 8765 isn't published), so every request arrives from Caddy and the
key comes from X-Forwarded-For. It is the *last* address. Caddy trusts no
proxies here, so it ignores any X-Forwarded-For the client sent and sets the
header to the client's address. In the ngrok fallback the backend listens on
127.0.0.1 only, and the rightmost entry is the one ngrok appended: anything a
client writes into the header itself comes before it. Either way a spoofed
header can't dodge the limit. Without the header (local development), the
key is the client address.

Limits are per route, through the @limiter.limit decorator. slowapi checks
them when the endpoint function runs, after FastAPI's dependencies.
"""

import ipaddress
import warnings

from slowapi import Limiter
from starlette.requests import Request

# One public IP can be a whole Demo Day venue behind NAT: keep scan limits generous.
SCAN_LIMIT = "10/minute;60/hour"
CONFIRM_LIMIT = "20/minute"
READ_LIMIT = "60/minute"

# slowapi reads ./.env when it exists (our secrets) into its own config.
# Point it at a file that doesn't exist; it only warns about that.
_NO_CONFIG_FILE = "slowapi-config-not-used.env"


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def client_address(request: Request) -> str:
    """The last X-Forwarded-For address (Caddy's, or ngrok's in the fallback) if it's a valid IP, else the socket peer."""
    last = request.headers.get("x-forwarded-for", "").split(",")[-1].strip()
    if _is_ip(last):
        return last
    return request.client.host if request.client else "unknown"


def _make_limiter() -> Limiter:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return Limiter(key_func=client_address, config_filename=_NO_CONFIG_FILE)


limiter = _make_limiter()
