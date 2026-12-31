"""Что показываем владельцу: пункты, эпизоды, чаты, кнопки. Без базы и без Telegram."""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

from diane.people.stats import Stats


@dataclass(frozen=True)
class Explanation:
    context: str
    follow_up: str
    reason: str


@dataclass(frozen=True)
class ItemView:
    id: int
    type: str
    text: str
    status: str
    chat_id: int
    chat_title: str
    created_at: datetime
    due_date: date | None
    due_text: str | None
    snoozed_until: datetime | None
    suggested_done: bool
    closed_by: str | None = None
    explanation: Explanation | None = None
    seen_at: datetime | None = None  # когда это было в переписке (конец эпизода)
    remind_at: datetime | None = None  # когда напомнить (пункты из пересылки)


@dataclass(frozen=True)
class Button:
    """Кнопка под сообщением. С `web_app` открывает Mini App по адресу, `data` не нужен."""

    text: str
    data: str = ""
    web_app: str | None = None


Keyboard = list[list[Button]]


@dataclass(frozen=True)
class ChatView:
    id: int
    kind: str
    title: str
    mode: str
    messages_7d: int
    is_client: bool = False
    card_text: str | None = None  # карточка группы (память)


@dataclass(frozen=True)
class EpisodeBrief:
    id: int
    chat_title: str
    importance: int
    summary: str
    importance_reason: str


StaleReason = Literal["overdue", "woke", "done_hint"]


@dataclass(frozen=True)
class StaleItem:
    item: ItemView
    reason: StaleReason


@dataclass(frozen=True)
class PersonView:
    """Человек из личного чата: метка, статистика, карточка памяти."""

    chat_id: int
    name: str
    username: str | None
    label: str | None  # important / ignore / None
    important: bool  # автоматически или меткой, без «игнорировать»
    important_auto: bool
    stats: Stats | None
    card_text: str | None
    card_updated_at: datetime | None


@dataclass(frozen=True)
class SignalView:
    """Сигнал для карточки: эпизод и его пункты (главный первым) в текущем статусе."""

    alert_id: int
    chat_title: str
    summary: str
    reason: str
    end_at: datetime  # последнее сообщение эпизода
    items: list[ItemView]
    reaction: str | None  # important / not_important / None
