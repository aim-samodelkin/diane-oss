"""Что Mini App показывает владельцу. Тексты переписки — только в ответ на запрос владельца."""

from dataclasses import dataclass
from datetime import datetime

from diane.views import ItemView


@dataclass(frozen=True)
class MessageView:
    chat_id: int
    message_id: int
    date: datetime
    sender_name: str | None  # None у исходящих: это владелец
    outgoing: bool
    text: str
    reply_to: int | None
    media_type: str | None
    edited: bool
    deleted: bool


@dataclass(frozen=True)
class EpisodeView:
    id: int
    chat_id: int
    start_at: datetime
    end_at: datetime
    message_count: int
    summary: str | None
    importance: int | None
    importance_reason: str | None
    messages: list[MessageView]


@dataclass(frozen=True)
class ItemDetail:
    item: ItemView
    chat_kind: str
    person_name: str | None
    episode: EpisodeView
    source_message_id: int | None
    done_episode: EpisodeView | None
    link: str | None


@dataclass(frozen=True)
class SearchHit:
    """Найденное сообщение. В `snippet` найденные слова между \x02 и \x03."""

    chat_id: int
    chat_title: str
    message_id: int
    date: datetime
    sender_name: str | None
    outgoing: bool
    snippet: str


@dataclass(frozen=True)
class ReportView:
    """Итог дня. `text` — HTML для Telegram (в списке пустой), `item_ids` — пункты по номерам."""

    id: int
    window_start: datetime
    window_end: datetime
    created_at: datetime
    text: str
    item_ids: list[int]
    kind: str = "daily"  # daily — итог дня, weekly — сводка недели


@dataclass(frozen=True)
class PersonView:
    """Человек из личного чата: сколько общались за 30 дней, когда последний раз.
    `important` — меткой владельца или по статистике этапа 5 (`contact_stats.important_auto`)."""

    id: int
    name: str
    username: str | None
    label: str | None
    chat_id: int
    messages_30d: int
    last_contact: datetime | None
    open_items: int
    important: bool
