import pytest

from app.config import ConfigError, load_settings, parse_bool, parse_budget, parse_origins

SECRET = "s3cret-value-that-must-not-leak"

VALID_ENV = {
    "ANTHROPIC_API_KEY": SECRET,
    "DATABASE_URL": "postgresql://user:" + SECRET + "@host:5432/postgres",
    "SUPABASE_URL": "https://example.supabase.co",
    "SUPABASE_SECRET_KEY": SECRET,
    "DEMO_ACCESS_CODE": SECRET,
    "DAILY_BUDGET_USD": "2.5",
}


def test_loads_valid_env_with_defaults():
    s = load_settings(VALID_ENV)
    assert s.daily_budget_usd == 2.5
    assert s.allowed_origins == ("http://localhost:3000",)
    assert s.enable_browser is True
    assert s.enable_local_embeddings is False


def test_missing_variables_are_all_named():
    env = {k: v for k, v in VALID_ENV.items() if k not in {"DATABASE_URL", "DEMO_ACCESS_CODE"}}
    with pytest.raises(ConfigError) as err:
        load_settings(env)
    assert "DATABASE_URL" in str(err.value)
    assert "DEMO_ACCESS_CODE" in str(err.value)
    assert SECRET not in str(err.value)


def test_blank_value_counts_as_missing():
    with pytest.raises(ConfigError, match="ANTHROPIC_API_KEY"):
        load_settings({**VALID_ENV, "ANTHROPIC_API_KEY": "   "})


def test_invalid_values_never_appear_in_errors():
    with pytest.raises(ConfigError) as err:
        load_settings({**VALID_ENV, "ENABLE_BROWSER": SECRET})
    assert "ENABLE_BROWSER" in str(err.value)
    assert SECRET not in str(err.value)


def test_repr_hides_secrets():
    assert SECRET not in repr(load_settings(VALID_ENV))


def test_flags_and_origins_from_env():
    s = load_settings({
        **VALID_ENV,
        "ENABLE_BROWSER": "False",
        "ENABLE_LOCAL_EMBEDDINGS": " yes ",
        "ALLOWED_ORIGINS": " http://localhost:3000 , https://truescale-flax.vercel.app,,",
    })
    assert s.enable_browser is False
    assert s.enable_local_embeddings is True
    assert s.allowed_origins == ("http://localhost:3000", "https://truescale-flax.vercel.app")


def test_empty_origins_list_is_rejected():
    with pytest.raises(ConfigError, match="ALLOWED_ORIGINS"):
        load_settings({**VALID_ENV, "ALLOWED_ORIGINS": " , "})


@pytest.mark.parametrize("raw", ["1", "true", "TRUE", "yes", "on"])
def test_parse_bool_true(raw):
    assert parse_bool("X", raw) is True


@pytest.mark.parametrize("raw", ["0", "false", "No", "off"])
def test_parse_bool_false(raw):
    assert parse_bool("X", raw) is False


def test_parse_bool_rejects_other_values():
    with pytest.raises(ConfigError, match="X must be true or false"):
        parse_bool("X", "maybe")


@pytest.mark.parametrize("raw", ["abc", "-1"])
def test_parse_budget_rejects_bad_values(raw):
    with pytest.raises(ConfigError, match="DAILY_BUDGET_USD"):
        parse_budget(raw)


def test_parse_origins_strips_and_drops_empty():
    assert parse_origins(" a , ,b,") == ("a", "b")


def test_max_scan_usd_defaults_to_ten_cents():
    assert load_settings(VALID_ENV).max_scan_usd == 0.10
    assert load_settings({**VALID_ENV, "MAX_SCAN_USD": " "}).max_scan_usd == 0.10


def test_max_scan_usd_is_read_and_checked():
    assert load_settings({**VALID_ENV, "MAX_SCAN_USD": "0.25"}).max_scan_usd == 0.25
    with pytest.raises(ConfigError, match="MAX_SCAN_USD must be a number"):
        load_settings({**VALID_ENV, "MAX_SCAN_USD": "ten cents"})
    with pytest.raises(ConfigError, match="MAX_SCAN_USD must not be negative"):
        load_settings({**VALID_ENV, "MAX_SCAN_USD": "-1"})



# --- the auto 3D model ---------------------------------------------------------------


def test_auto_3d_defaults():
    s = load_settings(VALID_ENV)
    assert s.enable_auto_3d is False
    assert s.hf_token == ""
    assert s.model3d_space == "microsoft/TRELLIS.2"
    assert s.model3d_timeout_s == 180
    assert s.model3d_max_jobs == 1


def test_auto_3d_settings_are_read():
    s = load_settings({
        **VALID_ENV, "ENABLE_AUTO_3D": "true", "HF_TOKEN": SECRET, "MODEL3D_SPACE": "someone/other-space",
        "MODEL3D_TIMEOUT_S": "240", "MODEL3D_MAX_JOBS": "2",
    })
    assert (s.enable_auto_3d, s.hf_token, s.model3d_space) == (True, SECRET, "someone/other-space")
    assert (s.model3d_timeout_s, s.model3d_max_jobs) == (240, 2)
    assert SECRET not in repr(s)


def test_auto_3d_needs_the_token():
    with pytest.raises(ConfigError, match="HF_TOKEN") as err:
        load_settings({**VALID_ENV, "ENABLE_AUTO_3D": "true"})
    assert SECRET not in str(err.value)


@pytest.mark.parametrize("name, value", [
    ("MODEL3D_TIMEOUT_S", "soon"), ("MODEL3D_TIMEOUT_S", "0"), ("MODEL3D_MAX_JOBS", "-1"), ("MODEL3D_MAX_JOBS", "1.5"),
])
def test_bad_numbers_are_refused_by_name(name, value):
    with pytest.raises(ConfigError, match=name) as err:
        load_settings({**VALID_ENV, name: value})
    assert value not in str(err.value)


def test_blank_numbers_use_the_defaults():
    s = load_settings({**VALID_ENV, "MODEL3D_TIMEOUT_S": " ", "MODEL3D_MAX_JOBS": ""})
    assert (s.model3d_timeout_s, s.model3d_max_jobs) == (180, 1)


# --- the dimension drawing reader -----------------------------------------------------------------


def test_diagram_reader_is_off_by_default_and_read_from_the_env():
    assert load_settings(VALID_ENV).enable_diagram_reader is False
    assert load_settings({**VALID_ENV, "ENABLE_DIAGRAM_READER": "true"}).enable_diagram_reader is True
    with pytest.raises(ConfigError, match="ENABLE_DIAGRAM_READER"):
        load_settings({**VALID_ENV, "ENABLE_DIAGRAM_READER": "maybe"})


def test_the_research_agent_gets_the_reader_only_with_the_flag_and_claude():
    import httpx

    from app.graph.context import live_context
    from app.llm.claude import Claude
    from tests.claude_fakes import FakeAnthropic

    async def save(_: object) -> None:
        return None

    on = load_settings({**VALID_ENV, "ENABLE_DIAGRAM_READER": "true"})
    claude = Claude(FakeAnthropic())
    assert live_context(httpx.AsyncClient(), on, save, claude).read_diagram is not None
    assert live_context(httpx.AsyncClient(), on, save).read_diagram is None
    assert live_context(httpx.AsyncClient(), load_settings(VALID_ENV), save, claude).read_diagram is None


# --- the offline fallback -----------------------------------------------------------------------


def test_replay_only_is_off_by_default_and_read_from_the_env():
    assert load_settings(VALID_ENV).demo_replay_only is False
    assert load_settings({**VALID_ENV, "DEMO_REPLAY_ONLY": "true"}).demo_replay_only is True
    with pytest.raises(ConfigError, match="DEMO_REPLAY_ONLY"):
        load_settings({**VALID_ENV, "DEMO_REPLAY_ONLY": "maybe"})
