"""Общие типы обработки: эпизоды, пункты, записи вызовов модели."""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal


@dataclass(frozen=True)
class MsgRef:
    message_id: int
    date: datetime
    reply_to: int | None
    chars: int


@dataclass(frozen=True)
class EpisodeTail:
    episode_id: int
    status: str
    start_at: datetime
    end_at: datetime
    message_count: int
    char_count: int
    message_ids: frozenset[int]


@dataclass
class Segment:
    """Кусок сообщений. `episode_id` задан — дописать в существующий эпизод.

    `parent_is_previous` — родитель ещё не имеет id: это эпизод предыдущего сегмента
    в том же вызове `apply_segments`. Тогда `parent_id` игнорируется.
    """

    episode_id: int | None
    parent_id: int | None
    messages: list[MsgRef]
    parent_is_previous: bool = False


@dataclass(frozen=True)
class CtxMessage:
    message_id: int
    date: datetime
    sender_id: int | None
    sender_name: str
    is_outgoing: bool
    reply_to: int | None
    text: str
    media_type: str | None


@dataclass(frozen=True)
class OpenItem:
    id: int
    type: str
    text: str
    person_id: int | None
    due_date: date | None


@dataclass(frozen=True)
class EpisodeContext:
    episode_id: int
    chat_id: int
    chat_kind: str
    chat_title: str
    participants: int | None
    mode: str
    person_label: str | None
    start_at: datetime
    end_at: datetime
    messages: list[CtxMessage]
    parent_summary: str | None
    open_items: list[OpenItem]
    # episodes.message_count на момент загрузки: изменился к сохранению — разбор устарел
    message_count: int
    is_client: bool = False


@dataclass(frozen=True)
class NewItem:
    type: str
    text: str
    person_id: int | None
    source_message_id: int | None
    due_date: date | None
    due_text: str | None
    dedup_key: str


@dataclass(frozen=True)
class LLMCallRecord:
    task: str
    model: str
    episode_id: int | None
    prompt_tokens: int
    completion_tokens: int
    cost_usd: Decimal
    duration_ms: int
    ok: bool
    error: str | None


@dataclass(frozen=True)
class AnalysisRecord:
    summary: str
    topics: list[str]
    entities: list[dict[str, str]]
    importance: int
    importance_model: int
    importance_reason: str
    model: str
    prompt_version: str
    cost_usd: Decimal
