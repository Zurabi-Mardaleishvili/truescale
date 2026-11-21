"""Typed settings from environment variables.

Variable names match agent-service/.env.example and plan section 11.
Errors name the variable and the problem, never its value.
LANGSMITH_TRACING is read here (off by default); LangSmith itself reads the
other LANGSMITH_* variables.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass, field

DEFAULT_ALLOWED_ORIGINS = "http://localhost:3000"
DEFAULT_MAX_SCAN_USD = 0.10  # MAX_SCAN_USD: estimated Claude spend allowed per scan (plan 3.8)

REQUIRED = (
    "ANTHROPIC_API_KEY",
    "DATABASE_URL",
    "SUPABASE_URL",
    "SUPABASE_SECRET_KEY",
    "DEMO_ACCESS_CODE",
    "DAILY_BUDGET_USD",
)

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


class ConfigError(RuntimeError):
    """Raised at startup when environment variables are missing or invalid."""


# --- Claude prices (plan section 3.8: the daily budget is estimated from these) -------------


@dataclass(frozen=True)
class ModelPrice:
    """US dollars per million tokens."""

    input: float
    output: float
    cache_write_5m: float  # usually 1.25 × input
    cache_write_1h: float  # usually 2 × input
    cache_read: float  # usually 0.1 × input


# Checked against https://platform.claude.com/docs/en/about-claude/pricing on 2026-11-21.
# Haiku has a higher rate for prompts over 100K tokens; scans trim the page text far
# below that (app/llm/extract.py), so only the standard rate is listed.
MODEL_PRICES: dict[str, ModelPrice] = {
    "claude-haiku-5-5": ModelPrice(input=0.10, output=0.50, cache_write_5m=0.125, cache_write_1h=0.20, cache_read=0.01),
    "claude-sonnet-5-5": ModelPrice(input=2.00, output=10.00, cache_write_5m=2.50, cache_write_1h=4.00, cache_read=0.10),
}
WEB_SEARCH_USD_PER_1K = 10.00  # per 1,000 web searches (web fetch costs only its tokens)
PRICES_CONFIRMED = True  # set to False when prices change and need checking; startup then logs a warning


@dataclass(frozen=True)
class Settings:
    # repr=False keeps secrets out of logs and tracebacks.
    anthropic_api_key: str = field(repr=False)
    database_url: str = field(repr=False)
    supabase_url: str
    supabase_secret_key: str = field(repr=False)
    demo_access_code: str = field(repr=False)
    daily_budget_usd: float
    allowed_origins: tuple[str, ...]
    enable_browser: bool
    enable_local_embeddings: bool
    # Development only: serve store pages from eval/fixtures/ instead of the network.
    dev_fixtures: bool = False
    langsmith_tracing: bool = False  # LANGSMITH_TRACING; app/observability/langsmith.py
    max_scan_usd: float = DEFAULT_MAX_SCAN_USD  # MAX_SCAN_USD; app/budget/scan.py


def parse_origins(raw: str) -> tuple[str, ...]:
    """Split a comma-separated list, stripping spaces and dropping empty entries."""
    return tuple(origin.strip() for origin in raw.split(",") if origin.strip())


def parse_bool(name: str, raw: str) -> bool:
    value = raw.strip().lower()
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    raise ConfigError(f"{name} must be true or false.")


def parse_budget(raw: str, name: str = "DAILY_BUDGET_USD") -> float:
    try:
        value = float(raw)
    except ValueError:
        raise ConfigError(f"{name} must be a number.") from None
    if value < 0:
        raise ConfigError(f"{name} must not be negative.")
    return value


def _missing(env: Mapping[str, str]) -> list[str]:
    return [name for name in REQUIRED if not env.get(name, "").strip()]


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Read settings from `env` (default: os.environ); raise ConfigError if unusable."""
    env = os.environ if env is None else env
    missing = _missing(env)
    if missing:
        raise ConfigError(
            "Missing required environment variables: " + ", ".join(missing)
            + ". See agent-service/.env.example and start the backend with --env-file .env."
        )
    tracing = parse_bool("LANGSMITH_TRACING", env.get("LANGSMITH_TRACING", "false"))
    if tracing and not env.get("LANGSMITH_API_KEY", "").strip():
        raise ConfigError("LANGSMITH_TRACING is on but LANGSMITH_API_KEY is missing.")
    origins = parse_origins(env.get("ALLOWED_ORIGINS", DEFAULT_ALLOWED_ORIGINS))
    if not origins:
        raise ConfigError("ALLOWED_ORIGINS must list at least one origin.")
    return Settings(
        anthropic_api_key=env["ANTHROPIC_API_KEY"].strip(),
        database_url=env["DATABASE_URL"].strip(),
        supabase_url=env["SUPABASE_URL"].strip(),
        supabase_secret_key=env["SUPABASE_SECRET_KEY"].strip(),
        demo_access_code=env["DEMO_ACCESS_CODE"].strip(),
        daily_budget_usd=parse_budget(env["DAILY_BUDGET_USD"]),
        allowed_origins=origins,
        enable_browser=parse_bool("ENABLE_BROWSER", env.get("ENABLE_BROWSER", "true")),
        enable_local_embeddings=parse_bool(
            "ENABLE_LOCAL_EMBEDDINGS", env.get("ENABLE_LOCAL_EMBEDDINGS", "false")
        ),
        dev_fixtures=parse_bool("DEV_FIXTURES", env.get("DEV_FIXTURES", "false")),
        langsmith_tracing=tracing,
        max_scan_usd=parse_budget(env.get("MAX_SCAN_USD", "").strip() or str(DEFAULT_MAX_SCAN_USD), "MAX_SCAN_USD"),
    )
