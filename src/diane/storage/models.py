"""Таблицы чатов, людей, сообщений, эпизодов, пунктов, вызовов модели, бота, здоровья,
статистики общения, памяти, сигналов, токенов агентов и векторов поиска."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy import BigInteger, ForeignKey, Index, Text
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from diane.search.embed import EMBED_DIM


class Base(DeclarativeBase):
    pass


def _now() -> Any:
    return sa.func.now()


class Chat(Base):
    __tablename__ = "chats"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    kind: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    participants: Mapped[int | None]
    is_bot: Mapped[bool]
    mode: Mapped[str] = mapped_column(Text)
    mode_manual: Mapped[bool] = mapped_column(server_default=sa.false())
    is_client: Mapped[bool] = mapped_column(server_default=sa.false())
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=_now())


class Person(Base):
    __tablename__ = "people"
    __table_args__ = (
        sa.CheckConstraint("label IN ('important', 'ignore')", name="people_label_check"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    first_name: Mapped[str | None] = mapped_column(Text)
    last_name: Mapped[str | None] = mapped_column(Text)
    username: Mapped[str | None] = mapped_column(Text)
    is_bot: Mapped[bool]
    label: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=_now())


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        Index("messages_tsv_idx", "tsv", postgresql_using="gin"),
        Index("messages_chat_date_idx", "chat_id", "date"),
        Index("messages_message_id_idx", "message_id"),
        Index("messages_episode_idx", "episode_id"),
    )

    chat_id: Mapped[int] = mapped_column(ForeignKey("chats.id"), primary_key=True)
    message_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    sender_id: Mapped[int | None] = mapped_column(BigInteger)
    date: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    text: Mapped[str] = mapped_column(Text)
    reply_to: Mapped[int | None] = mapped_column(BigInteger)
    is_outgoing: Mapped[bool]
    media_type: Mapped[str | None] = mapped_column(Text)
    media_meta: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=sa.text("'{}'"))
    edited: Mapped[bool] = mapped_column(server_default=sa.false())
    deleted: Mapped[bool] = mapped_column(server_default=sa.false())
    deleted_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    episode_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("episodes.id", ondelete="SET NULL")
    )
    tsv: Mapped[Any] = mapped_column(
        TSVECTOR,
        sa.Computed(
            "to_tsvector('russian', coalesce(text,''))"
            " || to_tsvector('english', coalesce(text,''))",
            persisted=True,
        ),
    )


class MessageEdit(Base):
    __tablename__ = "message_edits"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger)
    message_id: Mapped[int] = mapped_column(BigInteger)
    old_text: Mapped[str] = mapped_column(Text)
    edited_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))


class BackfillState(Base):
    __tablename__ = "backfill_state"

    chat_id: Mapped[int] = mapped_column(ForeignKey("chats.id"), primary_key=True)
    oldest_message_id: Mapped[int | None] = mapped_column(BigInteger)
    done: Mapped[bool] = mapped_column(server_default=sa.false())
    messages: Mapped[int] = mapped_column(server_default="0")
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=_now())


_TS = sa.DateTime(timezone=True)


class Episode(Base):
    __tablename__ = "episodes"
    __table_args__ = (
        sa.CheckConstraint(
            "status IN ('open', 'closed', 'analyzed', 'skipped', 'failed')",
            name="episodes_status_check",
        ),
        sa.CheckConstraint(
            "importance IS NULL OR importance BETWEEN 0 AND 3", name="episodes_importance_check"
        ),
        Index("episodes_chat_end_idx", "chat_id", "end_at"),
        Index("episodes_status_end_idx", "status", "end_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(ForeignKey("chats.id"))
    status: Mapped[str] = mapped_column(Text)
    start_at: Mapped[datetime] = mapped_column(_TS)
    end_at: Mapped[datetime] = mapped_column(_TS)
    first_message_id: Mapped[int] = mapped_column(BigInteger)
    last_message_id: Mapped[int] = mapped_column(BigInteger)
    message_count: Mapped[int]
    char_count: Mapped[int]
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("episodes.id"))
    summary: Mapped[str | None] = mapped_column(Text)
    topics: Mapped[list[Any]] = mapped_column(JSONB, server_default=sa.text("'[]'::jsonb"))
    entities: Mapped[list[Any]] = mapped_column(JSONB, server_default=sa.text("'[]'::jsonb"))
    importance: Mapped[int | None] = mapped_column(sa.SmallInteger)
    importance_model: Mapped[int | None] = mapped_column(sa.SmallInteger)
    importance_reason: Mapped[str | None] = mapped_column(Text)
    skip_reason: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(Text)
    prompt_version: Mapped[str | None] = mapped_column(Text)
    cost_usd: Mapped[Decimal] = mapped_column(sa.Numeric(12, 6), server_default="0")
    attempts: Mapped[int] = mapped_column(server_default="0")
    analyzed_at: Mapped[datetime | None] = mapped_column(_TS)
    created_at: Mapped[datetime] = mapped_column(_TS, server_default=_now())
    updated_at: Mapped[datetime] = mapped_column(_TS, server_default=_now())


class Item(Base):
    __tablename__ = "items"
    __table_args__ = (
        sa.CheckConstraint(
            "type IN ('promise_mine', 'promise_theirs', 'request_to_me', 'question_to_me',"
            " 'decision', 'deadline')",
            name="items_type_check",
        ),
        sa.CheckConstraint(
            "status IN ('open', 'done', 'cancelled', 'snoozed', 'archived')",
            name="items_status_check",
        ),
        sa.CheckConstraint("source IN ('analysis', 'forward')", name="items_source_check"),
        Index("items_status_type_idx", "status", "type"),
        Index("items_chat_status_idx", "chat_id", "status"),
        Index(
            "items_open_dedup_uq",
            "chat_id",
            "type",
            "dedup_key",
            unique=True,
            postgresql_where=sa.text(
                "status IN ('open', 'snoozed') OR (status='archived' AND source='analysis')"
            ),
        ),
        Index(
            "items_remind_idx",
            "remind_at",
            postgresql_where=sa.text("reminded_at IS NULL AND remind_at IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    type: Mapped[str] = mapped_column(Text)
    text: Mapped[str] = mapped_column(Text)
    chat_id: Mapped[int] = mapped_column(ForeignKey("chats.id"))
    episode_id: Mapped[int] = mapped_column(ForeignKey("episodes.id"))
    source_message_id: Mapped[int | None] = mapped_column(BigInteger)
    person_id: Mapped[int | None] = mapped_column(BigInteger)
    due_date: Mapped[date | None]
    due_text: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="open")
    snoozed_until: Mapped[datetime | None] = mapped_column(_TS)
    explanation: Mapped[dict[str, str] | None] = mapped_column(JSONB(none_as_null=True))
    card_checked_at: Mapped[datetime | None] = mapped_column(_TS)
    card_retry_at: Mapped[datetime | None] = mapped_column(_TS)
    in_focus: Mapped[bool] = mapped_column(server_default=sa.false())
    dedup_key: Mapped[str] = mapped_column(Text)
    last_seen_episode_id: Mapped[int | None] = mapped_column(ForeignKey("episodes.id"))
    suggested_done_episode_id: Mapped[int | None] = mapped_column(ForeignKey("episodes.id"))
    created_at: Mapped[datetime] = mapped_column(_TS, server_default=_now())
    updated_at: Mapped[datetime] = mapped_column(_TS, server_default=_now())
    closed_at: Mapped[datetime | None] = mapped_column(_TS)
    closed_by: Mapped[str | None] = mapped_column(Text)
    # откуда пункт: разбор эпизода моделью или пересланное боту сообщение
    source: Mapped[str] = mapped_column(Text, server_default="analysis")
    # напоминание: прислать карточку пункта в remind_at; reminded_at — когда прислали
    remind_at: Mapped[datetime | None] = mapped_column(_TS)
    reminded_at: Mapped[datetime | None] = mapped_column(_TS)


class LLMCall(Base):
    """Учёт вызовов модели. Текстов запроса и ответа здесь нет и не будет."""

    __tablename__ = "llm_calls"
    __table_args__ = (Index("llm_calls_created_idx", "created_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(_TS, server_default=_now())
    task: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text)
    episode_id: Mapped[int | None] = mapped_column(BigInteger)
    prompt_tokens: Mapped[int]
    completion_tokens: Mapped[int]
    cost_usd: Mapped[Decimal] = mapped_column(sa.Numeric(12, 6))
    duration_ms: Mapped[int]
    ok: Mapped[bool]
    error: Mapped[str | None] = mapped_column(Text)


class Feedback(Base):
    """Нажатия владельца на кнопки: какой пункт или сигнал, что сказал, когда."""

    __tablename__ = "feedback"
    __table_args__ = (
        sa.CheckConstraint(
            "target_type IN ('item', 'episode', 'report', 'alert')", name="feedback_target_check"
        ),
        sa.CheckConstraint(
            "kind IN ('done', 'cancel', 'snooze', 'wrong', 'undo', 'important',"
            " 'not_important', 'bad_draft', 'archive')",
            name="feedback_kind_check",
        ),
        Index("feedback_target_idx", "target_type", "target_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(_TS, server_default=_now())
    target_type: Mapped[str] = mapped_column(Text)
    target_id: Mapped[int] = mapped_column(BigInteger)
    kind: Mapped[str] = mapped_column(Text)
    snooze_days: Mapped[int | None]


class DailyReport(Base):
    """Итоги дня (`daily`) и по запросу (`today`): текст, окно, модель, отправка."""

    __tablename__ = "daily_reports"
    __table_args__ = (
        sa.CheckConstraint("kind IN ('daily', 'today', 'weekly')", name="daily_reports_kind_check"),
        Index("daily_reports_kind_end_idx", "kind", "window_end"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(Text)
    window_start: Mapped[datetime] = mapped_column(_TS)
    window_end: Mapped[datetime] = mapped_column(_TS)
    text: Mapped[str] = mapped_column(Text)
    item_ids: Mapped[list[Any]] = mapped_column(JSONB, server_default=sa.text("'[]'::jsonb"))
    model: Mapped[str | None] = mapped_column(Text)
    cost_usd: Mapped[Decimal] = mapped_column(sa.Numeric(12, 6), server_default="0")
    created_at: Mapped[datetime] = mapped_column(_TS, server_default=_now())
    sent_at: Mapped[datetime | None] = mapped_column(_TS)
    message_id: Mapped[int | None] = mapped_column(BigInteger)
    send_attempts: Mapped[int] = mapped_column(server_default="0")
    last_attempt_at: Mapped[datetime | None] = mapped_column(_TS)


class Heartbeat(Base):
    __tablename__ = "heartbeats"

    name: Mapped[str] = mapped_column(Text, primary_key=True)
    at: Mapped[datetime] = mapped_column(_TS)
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=sa.text("'{}'::jsonb"))


class OpsIncident(Base):
    """Простой сервиса или сбой задачи. Открытый инцидент по ключу — один."""

    __tablename__ = "ops_incidents"
    __table_args__ = (
        Index(
            "ops_incidents_open_uq",
            "key",
            unique=True,
            postgresql_where=sa.text("resolved_at IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(Text)
    opened_at: Mapped[datetime] = mapped_column(_TS)
    resolved_at: Mapped[datetime | None] = mapped_column(_TS)
    detail: Mapped[str | None] = mapped_column(Text)
    notified: Mapped[bool] = mapped_column(server_default=sa.false())
    resolved_notified: Mapped[bool] = mapped_column(server_default=sa.false())


class MessageMeta(Base):
    """Дата и направление сообщения личного чата. Без текста: только для статистики."""

    __tablename__ = "message_meta"
    __table_args__ = (Index("message_meta_chat_date_idx", "chat_id", "date"),)

    chat_id: Mapped[int] = mapped_column(ForeignKey("chats.id"), primary_key=True)
    message_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    date: Mapped[datetime] = mapped_column(_TS)
    is_outgoing: Mapped[bool]


class MetaBackfillState(Base):
    __tablename__ = "meta_backfill_state"

    chat_id: Mapped[int] = mapped_column(ForeignKey("chats.id"), primary_key=True)
    oldest_message_id: Mapped[int | None] = mapped_column(BigInteger)
    done: Mapped[bool] = mapped_column(server_default=sa.false())
    messages: Mapped[int] = mapped_column(server_default="0")
    updated_at: Mapped[datetime] = mapped_column(_TS, server_default=_now())


class ContactStats(Base):
    """Статистика общения по личному чату (chat_id = id собеседника)."""

    __tablename__ = "contact_stats"

    chat_id: Mapped[int] = mapped_column(
        ForeignKey("chats.id"), primary_key=True, autoincrement=False
    )
    msgs_7d: Mapped[int]
    msgs_30d: Mapped[int]
    msgs_prev90: Mapped[int]
    msgs_365d: Mapped[int]
    out_365d: Mapped[int]
    dialogs_365d: Mapped[int]
    median_gap_days: Mapped[Decimal | None] = mapped_column(sa.Numeric(8, 2))
    started_by_me: Mapped[Decimal | None] = mapped_column(sa.Numeric(4, 3))
    last_contact_at: Mapped[datetime | None] = mapped_column(_TS)
    last_incoming_at: Mapped[datetime | None] = mapped_column(_TS)
    last_outgoing_at: Mapped[datetime | None] = mapped_column(_TS)
    last_from_them: Mapped[bool]
    rank: Mapped[int]
    important_auto: Mapped[bool]
    computed_at: Mapped[datetime] = mapped_column(_TS)


class MemoryPerson(Base):
    """Карточка человека: строится по эпизодам его личного чата."""

    __tablename__ = "memory_people"

    person_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    card: Mapped[dict[str, Any]] = mapped_column(JSONB)
    text: Mapped[str] = mapped_column(Text)
    version: Mapped[int]
    prompt_version: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text)
    last_episode_id: Mapped[int] = mapped_column(BigInteger)
    updated_at: Mapped[datetime] = mapped_column(_TS)


class MemoryChat(Base):
    """Карточка группы."""

    __tablename__ = "memory_chats"

    chat_id: Mapped[int] = mapped_column(
        ForeignKey("chats.id"), primary_key=True, autoincrement=False
    )
    card: Mapped[dict[str, Any]] = mapped_column(JSONB)
    text: Mapped[str] = mapped_column(Text)
    version: Mapped[int]
    prompt_version: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text)
    last_episode_id: Mapped[int] = mapped_column(BigInteger)
    updated_at: Mapped[datetime] = mapped_column(_TS)


class JobRun(Base):
    """Последний выполненный слот задачи по расписанию (статистика, карточки, сводка)."""

    __tablename__ = "job_runs"

    name: Mapped[str] = mapped_column(Text, primary_key=True)
    last_slot: Mapped[datetime] = mapped_column(_TS)
    finished_at: Mapped[datetime] = mapped_column(_TS)


class EpisodeEmbedding(Base):
    """Вектор документа эпизода. Пересчёт: другая модель, появилось краткое содержание,
    изменилось число сообщений."""

    __tablename__ = "episode_embeddings"
    __table_args__ = (
        Index(
            "episode_embeddings_hnsw_idx",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    episode_id: Mapped[int] = mapped_column(
        ForeignKey("episodes.id", ondelete="CASCADE"), primary_key=True, autoincrement=False
    )
    model: Mapped[str] = mapped_column(Text)
    with_summary: Mapped[bool]
    message_count: Mapped[int]
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBED_DIM))
    created_at: Mapped[datetime] = mapped_column(_TS, server_default=_now())


class MessageEmbedding(Base):
    """Вектор длинного сообщения. `text_hash` — md5 текста: правка — пересчёт."""

    __tablename__ = "message_embeddings"
    __table_args__ = (
        sa.ForeignKeyConstraint(
            ["chat_id", "message_id"],
            ["messages.chat_id", "messages.message_id"],
            ondelete="CASCADE",
        ),
        Index(
            "message_embeddings_hnsw_idx",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    message_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    model: Mapped[str] = mapped_column(Text)
    text_hash: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBED_DIM))
    created_at: Mapped[datetime] = mapped_column(_TS, server_default=_now())


ALERT_STATUSES = ("pending", "sent", "over_limit", "duplicate", "dropped", "expired", "failed")


class Alert(Base):
    """Сигнал днём: один на эпизод. Пункты сигнала — `item_ids`, главный первым.

    pending — ждёт отправки (тихие часы, повтор); sent — отправлен; over_limit — сверх
    лимита дня; duplicate — все пункты уже были в сигналах; dropped — к отправке пункты
    закрыты; expired — ждал слишком долго; failed — Telegram не принял несколько раз.
    """

    __tablename__ = "alerts"
    __table_args__ = (
        sa.CheckConstraint(
            "status IN ('pending', 'sent', 'over_limit', 'duplicate', 'dropped', 'expired',"
            " 'failed')",
            name="alerts_status_check",
        ),
        sa.CheckConstraint(
            "reaction IS NULL OR reaction IN ('important', 'not_important')",
            name="alerts_reaction_check",
        ),
        sa.UniqueConstraint("episode_id", name="alerts_episode_uq"),
        Index("alerts_status_sent_idx", "status", "sent_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    episode_id: Mapped[int] = mapped_column(ForeignKey("episodes.id"))
    chat_id: Mapped[int] = mapped_column(ForeignKey("chats.id"))
    status: Mapped[str] = mapped_column(Text)
    item_ids: Mapped[list[Any]] = mapped_column(JSONB, server_default=sa.text("'[]'::jsonb"))
    end_at: Mapped[datetime] = mapped_column(_TS)
    created_at: Mapped[datetime] = mapped_column(_TS, server_default=_now())
    sent_at: Mapped[datetime | None] = mapped_column(_TS)
    message_id: Mapped[int | None] = mapped_column(BigInteger)
    send_attempts: Mapped[int] = mapped_column(server_default="0")
    reaction: Mapped[str | None] = mapped_column(Text)


class ApiToken(Base):
    """Токен внешнего агента. Хранится только sha256: сам токен показывается один раз."""

    __tablename__ = "api_tokens"
    __table_args__ = (
        sa.CheckConstraint("scope IN ('read')", name="api_tokens_scope_check"),
        sa.UniqueConstraint("name", name="api_tokens_name_uq"),
        sa.UniqueConstraint("token_hash", name="api_tokens_hash_uq"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(Text)
    token_hash: Mapped[str] = mapped_column(Text)
    scope: Mapped[str] = mapped_column(Text, server_default="read")
    created_at: Mapped[datetime] = mapped_column(_TS, server_default=_now())
    last_used_at: Mapped[datetime | None] = mapped_column(_TS)
    revoked_at: Mapped[datetime | None] = mapped_column(_TS)


class ApiRequest(Base):
    """Обращение агента: шаблон пути, статус, время. Без запросов и текстов."""

    __tablename__ = "api_requests"
    __table_args__ = (Index("api_requests_token_at_idx", "token_id", "at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    token_id: Mapped[int] = mapped_column(ForeignKey("api_tokens.id"))
    at: Mapped[datetime] = mapped_column(_TS, server_default=_now())
    method: Mapped[str] = mapped_column(Text)
    route: Mapped[str] = mapped_column(Text)
    status: Mapped[int]
    duration_ms: Mapped[int]
