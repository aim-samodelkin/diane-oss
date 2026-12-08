import pytest
from pydantic import ValidationError

from diane.config import Settings


def test_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@db:5432/diane")
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.environment == "dev"
    assert s.timezone == "Europe/Moscow"
    assert s.log_level == "INFO"


def test_missing_database_url_names_variable_without_leaking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("SOME_SECRET", "s3cr3t-value")
    with pytest.raises(ValidationError) as e:
        Settings(_env_file=None)  # type: ignore[call-arg]
    assert "database_url" in str(e.value).lower()
    assert "s3cr3t-value" not in str(e.value)


def test_database_url_password_not_in_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:topsecretpw@db:5432/diane")
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert "topsecretpw" not in repr(s)


def test_errors_do_not_echo_other_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("S3_ACCESS_KEY", "AKIDLEAKME123")
    with pytest.raises(ValidationError) as e:
        Settings(_env_file=None)  # type: ignore[call-arg]
    assert "AKIDLEAKME123" not in str(e.value)


def test_bad_scheme_error_does_not_echo_password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgres://diane:pw1234567890@postgres:5432/diane")
    with pytest.raises(ValidationError) as e:
        Settings(_env_file=None)  # type: ignore[call-arg]
    assert "pw1234567890" not in str(e.value)


@pytest.mark.parametrize("field", ["BACKUP_KEEP_DAILY", "BACKUP_KEEP_WEEKLY"])
def test_backup_keep_must_be_positive(monkeypatch: pytest.MonkeyPatch, field: str) -> None:
    # 0 удалил бы все бэкапы, включая только что загруженный
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@db:5432/diane")
    monkeypatch.setenv(field, "0")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)  # type: ignore[call-arg]


def test_telegram_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@db:5432/diane")
    names = ("TELEGRAM_API_ID", "TELEGRAM_API_HASH", "TELEGRAM_BOT_TOKEN", "OPENROUTER_API_KEY")
    for name in names:
        monkeypatch.delenv(name, raising=False)
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.telegram_api_id is None
    assert s.telegram_api_hash is None
    assert s.telegram_bot_token is None
    assert s.openrouter_api_key is None
    assert str(s.telegram_session_file) == "/secrets/telethon.session"
    assert s.tracking_max_group_size == 50
    assert s.tracking_size_pause == 3.0
    assert not s.client_chat_folder_name
    assert s.client_folder_sync_seconds == 300.0
    assert s.backfill_days == 30
    assert s.backfill_batch_size == 100


def test_telegram_secrets_not_in_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@db:5432/diane")
    monkeypatch.setenv("TELEGRAM_API_HASH", "hashleakme42")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tokenleakme42")
    monkeypatch.setenv("OPENROUTER_API_KEY", "keyleakme42")
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    text = repr(s)
    assert "hashleakme42" not in text
    assert "tokenleakme42" not in text
    assert "keyleakme42" not in text


def test_backfill_batch_size_capped_at_100(monkeypatch: pytest.MonkeyPatch) -> None:
    # лимит Telegram на один запрос истории — 100 сообщений
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@db:5432/diane")
    monkeypatch.setenv("BACKFILL_BATCH_SIZE", "101")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)  # type: ignore[call-arg]


def test_empty_env_values_mean_default(monkeypatch: pytest.MonkeyPatch) -> None:
    # .env.example содержит пустые TELEGRAM_API_ID= и S3_BUCKET= — настройки должны грузиться
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@db:5432/diane")
    monkeypatch.setenv("TELEGRAM_API_ID", "")
    monkeypatch.setenv("S3_BUCKET", "")
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.telegram_api_id is None
    assert s.s3_bucket is None


def test_empty_database_url_still_fails_naming_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "")
    with pytest.raises(ValidationError) as e:
        Settings(_env_file=None)  # type: ignore[call-arg]
    assert "database_url" in str(e.value).lower()


def test_backfill_notify_interval(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@db:5432/diane")
    assert Settings(_env_file=None).backfill_notify_interval == 1800  # type: ignore[call-arg]
    monkeypatch.setenv("BACKFILL_NOTIFY_INTERVAL", "30")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)  # type: ignore[call-arg]


def test_tracking_excluded_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@db:5432/diane")
    assert Settings(_env_file=None).tracking_excluded_ids == [777000, 42777]  # type: ignore[call-arg]
    monkeypatch.setenv("TRACKING_EXCLUDED_IDS", "[777000, 1234]")
    assert Settings(_env_file=None).tracking_excluded_ids == [777000, 1234]  # type: ignore[call-arg]


def test_llm_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    from decimal import Decimal

    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@db:5432/diane")
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.llm_model_analysis == "deepseek/deepseek-v4-flash-0731"
    assert s.llm_daily_budget_usd == Decimal("0.30")
    assert s.llm_monthly_budget_usd == Decimal("10")
    assert s.llm_priority_reserve_usd == Decimal("0.05")
    assert s.analysis_enabled is False
    assert s.episode_gap_minutes == 60
    assert s.owner_name is None
    assert s.owner_aliases == []


def test_owner_aliases_from_json_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@db:5432/diane")
    monkeypatch.setenv("OWNER_NAME", "Алекс")
    monkeypatch.setenv("OWNER_ALIASES", '["Алекс","@alex"]')
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.owner_names == ["Алекс", "@alex"]


@pytest.mark.parametrize(
    "var",
    [
        "ANALYSIS_BATCH",
        "ANALYSIS_MAX_ATTEMPTS",
        "ANALYSIS_ITEMS_MAX_AGE_DAYS",
    ],
)
def test_analysis_limits_must_be_positive(monkeypatch: pytest.MonkeyPatch, var: str) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@db:5432/diane")
    monkeypatch.setenv(var, "0")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)  # type: ignore[call-arg]


def test_analysis_min_chars_not_negative(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@db:5432/diane")
    monkeypatch.setenv("ANALYSIS_MIN_CHARS", "-1")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)  # type: ignore[call-arg]


def test_stage4_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import time

    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@db:5432/diane")
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.owner_telegram_id is None
    assert s.report_time == time(21, 0)
    assert s.report_send_empty is True
    assert s.health_stale_minutes == 10
    assert s.backup_stale_hours == 26


def test_report_time_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import time

    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@db:5432/diane")
    monkeypatch.setenv("REPORT_TIME", "20:30")
    monkeypatch.setenv("OWNER_TELEGRAM_ID", "12345")
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.report_time == time(20, 30)
    assert s.owner_telegram_id == 12345


def test_people_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@db:5432/diane")
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.stats_history_days == 365
    assert s.weekly_day == 6 and s.weekly_time.hour == 20
    assert s.weekly_stale_factor == 3.0 and s.weekly_stale_min_days == 14
    assert s.weekly_drop_ratio == 0.5 and s.weekly_unanswered_hours == 48
    assert s.memory_time.hour == 5 and s.stats_time.hour == 4


def test_embed_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@db:5432/diane")
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.embed_model == "intfloat/multilingual-e5-small"
    assert s.embed_url == "http://embedder:8001"
    assert str(s.embed_cache_dir) == "/models"
    assert (s.embed_threads, s.embed_batch, s.embed_pause) == (1, 4, 1.0)
    assert (s.embed_interval, s.embed_max_per_tick) == (60.0, 400)
    assert (s.embed_message_min_chars, s.embed_episode_chars) == (300, 2000)
    assert s.embed_enabled is True


def test_embed_batch_not_above_service_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    # сервис принимает не больше 64 текстов за запрос
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@db:5432/diane")
    monkeypatch.setenv("EMBED_BATCH", "65")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)  # type: ignore[call-arg]


def test_agent_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@db:5432/diane")
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.llm_model_agent == s.llm_model_draft == "deepseek/deepseek-v4-flash-0731"
    assert (s.agent_max_steps, s.agent_tool_chars) == (5, 6000)
    monkeypatch.setenv("AGENT_MAX_STEPS", "0")
    with pytest.raises(ValueError):
        Settings(_env_file=None)  # type: ignore[call-arg]


def test_signal_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import time

    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@db:5432/diane")
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.signals_enabled is True
    assert s.signal_min_importance == 3
    assert s.signal_daily_limit == 5
    assert s.signal_max_age_hours == 3
    assert (s.signal_quiet_start, s.signal_quiet_end) == (time(23, 0), time(8, 0))
    assert s.signal_pending_max_hours == 14
    assert s.signal_send_attempts == 3


def test_signal_settings_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import time

    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@db:5432/diane")
    monkeypatch.setenv("SIGNALS_ENABLED", "false")
    monkeypatch.setenv("SIGNAL_QUIET_START", "22:30")
    monkeypatch.setenv("SIGNAL_DAILY_LIMIT", "0")
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.signals_enabled is False
    assert s.signal_quiet_start == time(22, 30)
    assert s.signal_daily_limit == 0


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None),
        ("https://d.example/app/", "https://d.example/app/"),
        ("https://d.example/app", "https://d.example/app/"),
    ],
)
def test_webapp_url_normalized(raw: str | None, expected: str | None) -> None:
    from fakes import make_settings

    assert make_settings(webapp_url=raw).webapp_url == expected


@pytest.mark.parametrize(
    "raw", ["http://d.example/app/", "d.example/app/", "https://d/app/?x=1", "https://d/app/#a"]
)
def test_webapp_url_rejects_bad(raw: str) -> None:
    from fakes import make_settings

    with pytest.raises(ValueError):
        make_settings(webapp_url=raw)
