"""Настройки Дайаны из переменных окружения и `.env`."""

from datetime import time
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class AnalysisSettings(BaseSettings):
    """Настройки разбора эпизодов моделью. Без базы — их хватает для evals."""

    # hide_input_in_errors: в тексте ошибки нет значений переменных (там бывают секреты)
    # env_ignore_empty: пустое `KEY=` в .env значит «значение по умолчанию»
    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
        hide_input_in_errors=True,
        env_ignore_empty=True,
    )

    timezone: str = "Europe/Moscow"
    # Ключ OpenRouter нужен с этапа 3 (разбор эпизодов), вводится заранее.
    openrouter_api_key: SecretStr | None = None

    # Модель разбора (OpenRouter) и цены за 1M токенов — для оценки, если в ответе нет cost.
    llm_base_url: str = "https://openrouter.ai/api/v1"
    llm_model_analysis: str = "deepseek/deepseek-v4-flash-0731"
    # Модель «Главного» в итоге дня: один вызов на итог.
    llm_model_report: str = "deepseek/deepseek-v4-flash-0731"
    # Модель карточек людей и групп (память): вызов на карточку раз в день.
    llm_model_memory: str = "deepseek/deepseek-v4-flash-0731"
    # Модель вопросов Дайане (агентный цикл) и черновиков ответов: вызов на шаг.
    llm_model_agent: str = "deepseek/deepseek-v4-flash-0731"
    llm_model_draft: str = "deepseek/deepseek-v4-flash-0731"
    llm_timeout: float = 60.0
    llm_max_output_tokens: int = 2000
    llm_reasoning: bool = False
    llm_price_in_per_m: Decimal = Decimal("0.0434")
    llm_price_out_per_m: Decimal = Decimal("0.30")

    # Пункты ищем только в эпизодах моложе стольких дней.
    analysis_items_max_age_days: int = Field(default=30, ge=1)
    # Как зовут владельца в переписке (JSON-список в окружении).
    owner_name: str | None = None
    owner_aliases: list[str] = Field(default_factory=list)
    prompts_dir: Path = Path("prompts")

    @property
    def owner_names(self) -> list[str]:
        names = [self.owner_name or "", *self.owner_aliases]
        return list(dict.fromkeys(name.strip() for name in names if name.strip()))

    # Агент (вопросы владельца): не больше стольких вызовов модели на вопрос (до 3 инструментов
    # за вызов; на последнем инструменты выключены), результат инструмента — до стольких
    # символов в запросе.
    agent_max_steps: int = Field(default=5, ge=1, le=10)
    agent_tool_chars: int = Field(default=6000, ge=500)
    # Черновик ответа: столько последних исходящих сообщений владельца в чате — образцы стиля;
    # столько последних сообщений чата до пункта — контекст.
    draft_style_samples: int = Field(default=25, ge=0, le=100)
    draft_context_messages: int = Field(default=30, ge=1, le=100)


class Settings(AnalysisSettings):
    # Секрет: содержит пароль, поэтому SecretStr — не попадает в repr и логи.
    database_url: SecretStr
    environment: Literal["dev", "test", "prod"] = "dev"
    log_level: str = "INFO"

    # Бэкапы (diane.ops.backup). Без s3_bucket и backup_age_recipient бэкап не запустится.
    s3_endpoint: str | None = None
    s3_region: str | None = None
    s3_bucket: str | None = None
    s3_access_key: SecretStr | None = None
    s3_secret_key: SecretStr | None = None
    backup_age_recipient: str | None = None
    backup_keep_daily: int = Field(default=14, ge=1)
    backup_keep_weekly: int = Field(default=8, ge=1)

    # Telegram: чтение переписки (Telethon, только чтение) и бот Дайаны (aiogram).
    telegram_api_id: int | None = None
    telegram_api_hash: SecretStr | None = None
    telegram_session_file: Path = Path("/secrets/telethon.session")
    telegram_bot_token: SecretStr | None = None

    # Какие чаты отслеживаем: группы больше этого размера пропускаем.
    tracking_max_group_size: int = Field(default=50, ge=2)
    # Пауза между запросами размера группы (идут в фоне после старта), секунды.
    tracking_size_pause: float = Field(default=3.0, ge=0)
    # Папка Telegram задаёт клиентские группы; синхронизация — после прошлого прохода.
    client_chat_folder_name: str = ""
    client_folder_sync_seconds: float = Field(default=300.0, ge=5)
    # Чаты, которые не отслеживаем никогда: служебные чаты Telegram (777000 — «Telegram»,
    # коды входа). В окружении — JSON-список: TRACKING_EXCLUDED_IDS=[777000,42777]
    tracking_excluded_ids: list[int] = Field(default_factory=lambda: [777000, 42777])

    # Загрузка истории: глубина в днях, размер пачки (лимит Telegram — 100),
    # паузы в секундах между пачками и между чатами, запас к FloodWait.
    backfill_days: int = Field(default=30, ge=1)
    backfill_batch_size: int = Field(default=100, ge=1, le=100)
    backfill_batch_pause: float = 1.0
    backfill_chat_pause: float = 5.0
    floodwait_margin: float = Field(default=1.2, ge=1.0)
    # Прогресс загрузки истории боту — не чаще раза в столько секунд (итог — всегда).
    backfill_notify_interval: float = Field(default=1800.0, ge=60)

    # Эпизоды: пауза больше gap — новый эпизод; ответ на сообщение прошлого эпизода
    # в пределах окна держит эпизод; длинный эпизод режется по числу сообщений и символов.
    episode_gap_minutes: int = Field(default=60, ge=1)
    episode_reply_window_hours: float = Field(default=12, ge=0)
    episode_max_messages: int = Field(default=200, ge=10)
    episode_max_chars: int = Field(default=20000, ge=1000)

    # Бюджет, доллары. Фоновые задачи останавливаются на (дневной лимит - резерв).
    llm_daily_budget_usd: Decimal = Decimal("0.30")
    llm_monthly_budget_usd: Decimal = Decimal("10")
    llm_priority_reserve_usd: Decimal = Decimal("0.05")

    # Разбор эпизодов. Выключен, пока владелец не разрешит.
    analysis_enabled: bool = False
    auto_close_confirmed: bool = True
    focus_recent_days: int = Field(default=3, ge=1)
    focus_due_days: int = Field(default=7, ge=0)
    analysis_min_chars: int = Field(default=15, ge=0)
    item_card_batch: int = Field(default=4, ge=0, le=20)
    item_card_max_per_day: int = Field(default=100, ge=0)
    item_card_refresh_minutes: int = Field(default=10, ge=1)
    item_card_messages: int = Field(default=48, ge=12, le=150)
    item_card_chars: int = Field(default=500, ge=100, le=1500)
    analysis_batch: int = Field(default=20, ge=1)
    analysis_concurrency: int = Field(default=4, ge=1, le=8)
    analysis_max_attempts: int = Field(default=3, ge=1)
    # Слова срочности: поднимают нижнюю границу важности до 2.
    urgent_words: list[str] = Field(
        default_factory=lambda: ["срочно", "asap", "горит", "как можно скорее", "urgent"]
    )
    worker_interval: float = Field(default=60.0, ge=5)

    # Бот Дайаны отвечает только этому Telegram user_id (владелец). Без него бот не стартует,
    # итог дня и оповещения не отправляются.
    owner_telegram_id: int | None = Field(default=None, gt=0)

    # Итог дня: время по TIMEZONE; окно — от прошлого итога до этого времени.
    report_time: time = time(21, 0)
    report_send_empty: bool = True
    # Эпизоды в итог: важность не ниже, не больше штук, конец эпизода не раньше
    # (начало окна - столько часов): фоновый разбор старой истории в итог не попадает.
    report_min_importance: int = Field(default=1, ge=0, le=3)
    report_max_episodes: int = Field(default=40, ge=1)
    report_lookback_hours: int = Field(default=48, ge=1)
    # Раздел «Висит» — не больше стольких пунктов (лимит остальных разделов — в шаблоне).
    report_stale_limit: int = Field(default=10, ge=0)

    # Оповещения: heartbeat раз в столько секунд; нет heartbeat дольше — простой.
    health_beat_seconds: float = Field(default=60.0, ge=10)
    health_stale_minutes: int = Field(default=10, ge=2)
    backup_stale_hours: int = Field(default=26, ge=1)
    # Столько тиков worker подряд с ошибкой — сообщение владельцу.
    tick_fail_alert: int = Field(default=3, ge=1)

    # Счётчики личных чатов для статистики: дата и направление сообщений (без текста) за
    # столько дней. reader грузит их после истории, теми же паузами.
    stats_history_days: int = Field(default=365, ge=30)
    meta_backfill_enabled: bool = True
    # Диалог — сообщения с паузами меньше стольких часов.
    stats_dialog_gap_hours: float = Field(default=6.0, gt=0)
    # Пересчёт contact_stats раз в день в это время (TIMEZONE).
    stats_time: time = time(4, 0)
    # Важные автоматически: топ N по сообщениям за STATS_HISTORY_DAYS, не меньше min.
    people_top_n: int = Field(default=30, ge=1)
    people_min_messages: int = Field(default=50, ge=1)

    # Недельная сводка: день недели (0 — понедельник, 6 — воскресенье) и время.
    weekly_day: int = Field(default=6, ge=0, le=6)
    weekly_time: time = time(20, 0)
    # «Давно не общались»: прошло больше factor × обычный интервал и больше min дней.
    weekly_stale_factor: float = Field(default=3.0, gt=0)
    weekly_stale_min_days: int = Field(default=14, ge=1)
    # «Общение упало»: за 30 дней меньше ratio от среднего за 30 дней по предыдущим 90;
    # если среднее меньше min_prev сообщений — не считаем.
    weekly_drop_ratio: float = Field(default=0.5, gt=0, lt=1)
    weekly_drop_min_prev: float = Field(default=10.0, ge=0)
    # «Не ответил»: последнее сообщение от собеседника старше часов и не старше дней.
    weekly_unanswered_hours: int = Field(default=48, ge=1)
    weekly_unanswered_max_days: int = Field(default=14, ge=1)
    weekly_list_limit: int = Field(default=10, ge=1)

    # Карточки людей и групп: раз в день в это время, не больше вызовов в день,
    # не больше новых эпизодов на карточку.
    memory_time: time = time(5, 0)
    memory_max_per_day: int = Field(default=200, ge=1)
    memory_max_episodes: int = Field(default=40, ge=1)
    # Mini App: адрес (https://…/app/; пусто — кнопок Mini App в боте нет), срок initData,
    # папка сборки фронта, которую раздаёт api.
    webapp_url: str | None = None
    webapp_auth_max_age_hours: int = Field(default=24, ge=1)
    webapp_dist: Path = Path("webapp/dist")

    @field_validator("webapp_url")
    @classmethod
    def _webapp_https(cls, v: str | None) -> str | None:
        """Telegram принимает web_app-кнопки только с https. Опечатка здесь уронила бы
        бота и итог дня, поэтому проверяем при старте."""
        if v is None:
            return None
        if not v.startswith("https://") or "?" in v or "#" in v or " " in v:
            raise ValueError("WEBAPP_URL: https://домен/app/ без ? и #")
        return v if v.endswith("/") else v + "/"

    # Сигналы днём: эпизод важности от SIGNAL_MIN_IMPORTANCE приходит владельцу сразу после
    # разбора, если его последнее сообщение моложе SIGNAL_MAX_AGE_HOURS (история и
    # разобранное после простоя — только в итог дня). Не больше SIGNAL_DAILY_LIMIT в сутки
    # по TIMEZONE, остальное — в итоге. В тихие часы сигналы ждут до SIGNAL_QUIET_END;
    # если с последнего сообщения эпизода прошло больше SIGNAL_PENDING_MAX_HOURS, не шлём
    # (так же и при недоступном Telegram). Telegram отверг текст столько раз — бросаем.
    signals_enabled: bool = True
    signal_min_importance: int = Field(default=3, ge=1, le=3)
    signal_daily_limit: int = Field(default=5, ge=0)
    signal_max_age_hours: float = Field(default=3.0, gt=0)
    signal_quiet_start: time = time(23, 0)
    signal_quiet_end: time = time(8, 0)
    signal_pending_max_hours: float = Field(default=14.0, gt=0)
    signal_send_attempts: int = Field(default=3, ge=1)
    # API для агентов (/api/v1/agent/*): запросов в минуту на токен; сверх — 429.
    agent_rate_per_minute: int = Field(default=60, ge=1)
    # Вопросов Дайане (/ask, ask_diane в MCP) в час на токен: вопрос стоит денег. Сверх — 429.
    agent_ask_per_hour: int = Field(default=20, ge=1)

    # Эмбеддинги (сервис embedder): локальная модель fastembed, папка с файлами модели,
    # потоки ONNX. Бот и api берут векторы запросов по EMBED_URL внутри docker-сети.
    embed_model: str = "intfloat/multilingual-e5-small"
    embed_url: str = "http://embedder:8001"
    embed_cache_dir: Path = Path("/models")
    embed_threads: int = Field(default=1, ge=1, le=4)
    # Фоновая векторизация: пачка текстов за вызов модели, пауза между пачками, секунды;
    # проход раз в EMBED_INTERVAL секунд, не больше EMBED_MAX_PER_TICK текстов за проход.
    # false — фон не работает, векторы запросов сервис отдаёт.
    embed_enabled: bool = True
    embed_batch: int = Field(default=4, ge=1, le=64)
    embed_pause: float = Field(default=1.0, ge=0)
    embed_interval: float = Field(default=60.0, ge=5)
    embed_max_per_tick: int = Field(default=400, ge=1)
    # Сообщение векторизуем отдельно, если текст не короче; документ эпизода — до стольких
    # символов (модель читает ~512 токенов).
    embed_message_min_chars: int = Field(default=300, ge=1)
    embed_episode_chars: int = Field(default=2000, ge=100)

    # Поиск (бот, агент, API): столько мест в ответе после слияния слов и смысла.
    search_limit: int = Field(default=8, ge=1, le=50)

    @field_validator("database_url")
    @classmethod
    def _postgres_only(cls, v: SecretStr) -> SecretStr:
        if not v.get_secret_value().startswith(("postgresql://", "postgresql+asyncpg://")):
            raise ValueError("ожидается адрес PostgreSQL: postgresql+asyncpg://…")
        return v


@lru_cache
def get_settings() -> Settings:
    return Settings()
