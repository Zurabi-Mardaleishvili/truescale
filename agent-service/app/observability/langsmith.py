"""LangSmith tracing, only when LANGSMITH_TRACING=true (off by default).

When on, one LangSmith client becomes the default for every trace: the
Anthropic client wrapper (app/llm/claude.py) and LangGraph's own node traces.
Its anonymizer scrubs inputs, outputs, metadata and error tracebacks on this
machine, before upload, with LangSmith's built-in secret patterns plus the
exact values of the secret .env variables (and the database password on its
own). Those values stay in memory, inside the compiled patterns.

When off, tracing is switched off explicitly, so a stray LANGCHAIN_TRACING_V2
or LANGSMITH_TRACING_V2 can't turn it on.

A safeguard: if LangSmith rejects an upload with 401 or 403 (a wrong key or
project), tracing is switched off for the rest of the process with one
warning, instead of slowing every scan with uploads that fail. The upload
errors arrive on LangSmith's background thread, so tracing is switched on and
off through its process-wide flag only (never pinned in the server's context,
which would outrank it).
"""

import contextvars
import logging
import re
import threading
from collections.abc import Callable, Iterable, Mapping
from typing import Any
from urllib.parse import urlsplit

import langsmith
from langsmith.anonymizer import DEFAULT_SECRET_RULES, SECRET_PLACEHOLDER, StringNodeRule, create_anonymizer
from langsmith.utils import LangSmithAuthError

log = logging.getLogger(__name__)

SECRET_ENV_NAMES = (
    "ANTHROPIC_API_KEY",
    "DATABASE_URL",
    "SUPABASE_SECRET_KEY",
    "DEMO_ACCESS_CODE",
    "LANGSMITH_API_KEY",
)
MIN_SECRET_LENGTH = 4  # shorter values would blank out ordinary words and numbers
PLACEHOLDER = SECRET_PLACEHOLDER  # the same mark LangSmith's own rules use


def env_secrets(env: Mapping[str, str]) -> list[str]:
    """The secret .env values to scrub, plus the password inside DATABASE_URL."""
    values = [env.get(name, "").strip() for name in SECRET_ENV_NAMES]
    try:
        password = urlsplit(env.get("DATABASE_URL", "").strip()).password
    except ValueError:
        password = None
    return [v for v in [*values, password or ""] if len(v) >= MIN_SECRET_LENGTH]


def secret_rules(secrets: Iterable[str]) -> list[StringNodeRule]:
    """One exact-match rule per value, longest first (a URL before the password inside it)."""
    unique = sorted(set(secrets), key=len, reverse=True)
    return [{"pattern": re.compile(re.escape(value)), "replace": PLACEHOLDER} for value in unique]


def secret_anonymizer(secrets: Iterable[str]) -> Callable[[Any], Any]:
    """The exact .env values first (so a whole DATABASE_URL goes, not just its password), then
    LangSmith's built-in secret patterns (API keys, tokens, connection-string passwords, ...)."""
    return create_anonymizer([*secret_rules(secrets), *DEFAULT_SECRET_RULES], max_depth=24)


_STATUS = re.compile(r"\b40[13]\b")  # "403 Client Error: Forbidden"


def is_auth_failure(error: BaseException) -> bool:
    """A LangSmith upload rejected with 401 or 403 (also inside an exception group)."""
    if isinstance(error, LangSmithAuthError) or _STATUS.search(str(error)):
        return True
    return any(is_auth_failure(e) for e in getattr(error, "exceptions", ()) or ())


class TracingGuard:
    """LangSmith's tracing_error_callback: the first 401/403 switches tracing off, with one warning."""

    def __init__(self) -> None:
        self.tripped = False
        self._lock = threading.Lock()

    def __call__(self, error: Exception) -> None:
        if not is_auth_failure(error):
            return
        with self._lock:
            if self.tripped:
                return
            self.tripped = True
        langsmith.configure(enabled=False)
        log.warning("LangSmith rejected a trace upload (401/403: check LANGSMITH_API_KEY and LANGSMITH_PROJECT); "
                    "tracing is off for the rest of this process")


def setup_tracing(enabled: bool, secrets: Iterable[str]) -> langsmith.Client | None:
    """Make the scrubbing client the default for all traces and return it; None when tracing is off."""
    if not enabled:
        langsmith.configure(enabled=False)
        return None
    client = langsmith.Client(anonymizer=secret_anonymizer(secrets), tracing_error_callback=TracingGuard())
    # Clear any value pinned in this context, then set the process-wide flag from a throwaway
    # context: a pinned value would outrank it, and TracingGuard couldn't turn tracing off.
    langsmith.configure(enabled=None)
    contextvars.copy_context().run(langsmith.configure, client=client, enabled=True)
    log.info("LangSmith tracing is on (secrets are scrubbed before upload)")
    return client
