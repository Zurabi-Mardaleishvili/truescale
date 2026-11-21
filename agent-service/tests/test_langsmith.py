"""LangSmith tracing: off by default, and secrets never leave in a trace."""

import threading

import langsmith
import pytest
from langsmith.utils import LangSmithAuthError, LangSmithError, LangSmithExceptionGroup, tracing_is_enabled

from app.config import ConfigError, load_settings
from app.llm.claude import make_client
from app.observability.langsmith import (
    PLACEHOLDER,
    TracingGuard,
    env_secrets,
    is_auth_failure,
    secret_anonymizer,
    setup_tracing,
)
from tests.test_config import VALID_ENV

ENV = {
    "ANTHROPIC_API_KEY": "sk-ant-api03-" + "A" * 40,
    "DATABASE_URL": "postgresql://postgres.abc:Pa55word-xyz@aws-0.pooler.supabase.com:5432/postgres",
    "SUPABASE_SECRET_KEY": "sb_secret_abcdefgh",
    "DEMO_ACCESS_CODE": "tbilisi-28",
    "LANGSMITH_API_KEY": "lsv2_pt_" + "b" * 32 + "_c1",
    "SUPABASE_URL": "https://abc.supabase.co",  # not a secret
}


@pytest.fixture(autouse=True)
def tracing_off_afterwards():
    yield
    langsmith.configure(client=None, enabled=False)


def test_env_secrets_include_the_database_password():
    secrets = env_secrets(ENV)
    assert set(secrets) == {
        ENV["ANTHROPIC_API_KEY"], ENV["DATABASE_URL"], ENV["SUPABASE_SECRET_KEY"],
        ENV["DEMO_ACCESS_CODE"], ENV["LANGSMITH_API_KEY"], "Pa55word-xyz",
    }


def test_env_secrets_skip_missing_and_tiny_values():
    assert env_secrets({"DEMO_ACCESS_CODE": "abc", "DATABASE_URL": "not a url"}) == ["not a url"]
    assert env_secrets({}) == []


def test_anonymizer_scrubs_every_secret_wherever_it_appears():
    scrub = secret_anonymizer(env_secrets(ENV))
    inputs = {
        "messages": [{"role": "user", "content": [{"type": "text", "text": f"code {ENV['DEMO_ACCESS_CODE']} here"}]}],
        "system": f"db {ENV['DATABASE_URL']}",
        "note": "password Pa55word-xyz alone",
        "keys": [ENV["ANTHROPIC_API_KEY"], ENV["SUPABASE_SECRET_KEY"], ENV["LANGSMITH_API_KEY"]],
        "site": ENV["SUPABASE_URL"],
    }
    out = scrub(inputs)
    flat = repr(out)
    for secret in env_secrets(ENV):
        assert secret not in flat
    assert out["messages"][0]["content"][0]["text"] == f"code {PLACEHOLDER} here"
    assert out["system"] == f"db {PLACEHOLDER}"  # the whole URL, not just its password
    assert out["site"] == ENV["SUPABASE_URL"]


def test_anthropic_keys_are_scrubbed_even_if_not_in_env():
    scrub = secret_anonymizer([])
    assert "sk-ant-api03-" not in repr(scrub({"x": "sk-ant-api03-" + "Z" * 40}))


def test_tracing_off_means_no_tracer_even_if_langsmith_vars_say_on(monkeypatch):
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "true")
    assert setup_tracing(False, env_secrets(ENV)) is None
    assert tracing_is_enabled() is False
    client = make_client("sk-ant-test")
    assert "create" not in vars(client.messages)  # the SDK's own method, not wrapped


def test_tracing_on_scrubs_runs_and_wraps_the_anthropic_client(monkeypatch):
    monkeypatch.setenv("LANGSMITH_API_KEY", ENV["LANGSMITH_API_KEY"])
    tracer = setup_tracing(True, env_secrets(ENV))
    assert tracer is not None
    assert tracing_is_enabled() is True
    # The same client is the default for every trace, LangGraph's included.
    from langsmith.run_trees import get_cached_client
    assert get_cached_client() is tracer
    hidden = tracer._hide_run_inputs({"system": f"use {ENV['ANTHROPIC_API_KEY']}"})
    assert hidden == {"system": f"use {PLACEHOLDER}"}
    error = tracer._hide_run_error(f"HTTP 500 with x-access-code {ENV['DEMO_ACCESS_CODE']}")
    assert ENV["DEMO_ACCESS_CODE"] not in error
    client = make_client("sk-ant-test", tracer)
    assert "create" in vars(client.messages)  # replaced by LangSmith's tracing wrapper
    # ...but not stream: langsmith 0.15.1's stream reducer breaks on anthropic 2.9
    assert vars(client.messages)["stream"].__self__ is client.messages


def test_settings_tracing_is_off_by_default_and_needs_a_key():
    assert load_settings(VALID_ENV).langsmith_tracing is False
    with pytest.raises(ConfigError, match="LANGSMITH_API_KEY"):
        load_settings({**VALID_ENV, "LANGSMITH_TRACING": "true"})
    on = load_settings({**VALID_ENV, "LANGSMITH_TRACING": "true", "LANGSMITH_API_KEY": "lsv2_x"})
    assert on.langsmith_tracing is True


# --- the 401/403 safeguard ------------------------------------------------------------------------


def http_error(status: int) -> LangSmithError:
    return LangSmithError(f"Failed to POST /runs/multipart in LangSmith API. HTTPError('{status} Client Error: x')")


@pytest.mark.parametrize(("error", "auth"), [
    (LangSmithAuthError("Authentication failed for /runs/multipart."), True),
    (http_error(403), True),
    (http_error(401), True),
    (LangSmithExceptionGroup(exceptions=[http_error(500), http_error(403)]), True),
    (http_error(500), False),
    (LangSmithError("Connection error caused failure to POST /runs/multipart"), False),
    (LangSmithError("payload of 4030 bytes"), False),
])
def test_is_auth_failure(error, auth):
    assert is_auth_failure(error) is auth


def test_an_auth_failure_switches_tracing_off_once_for_the_whole_process(monkeypatch, caplog):
    monkeypatch.setenv("LANGSMITH_API_KEY", ENV["LANGSMITH_API_KEY"])
    tracer = setup_tracing(True, env_secrets(ENV))
    assert tracer is not None and tracing_is_enabled() is True
    guard = tracer._tracing_error_callback
    assert isinstance(guard, TracingGuard)

    guard(http_error(500))  # not an auth failure: tracing stays on
    assert tracing_is_enabled() is True and not guard.tripped

    # Upload errors arrive on LangSmith's background thread.
    for _ in range(3):
        thread = threading.Thread(target=guard, args=(http_error(403),))
        thread.start()
        thread.join()
    assert guard.tripped and tracing_is_enabled() is False  # seen from the server's own context too
    warnings = [r for r in caplog.records if "tracing is off for the rest of this process" in r.getMessage()]
    assert len(warnings) == 1
