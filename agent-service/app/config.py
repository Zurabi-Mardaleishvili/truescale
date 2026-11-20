"""Typed settings from environment variables.

Variable names match agent-service/.env.example and plan section 11.
Errors name the variable and the problem, never its value.
LANGSMITH_* variables are read directly by LangChain, so they aren't here.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass, field

DEFAULT_ALLOWED_ORIGINS = "http://localhost:3000"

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


def parse_budget(raw: str) -> float:
    try:
        value = float(raw)
    except ValueError:
        raise ConfigError("DAILY_BUDGET_USD must be a number.") from None
    if value < 0:
        raise ConfigError("DAILY_BUDGET_USD must not be negative.")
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
    )
