"""Типы читателя Telegram: не зависят от Telethon, чтобы остальной код их не знал."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any


class ChatKind(StrEnum):
    PRIVATE = "private"
    GROUP = "group"
    SUPERGROUP = "supergroup"
    CHANNEL = "channel"


class ChatMode(StrEnum):
    FULL = "full"
    MENTIONS = "mentions"
    OFF = "off"


@dataclass(frozen=True)
class ChatInfo:
    id: int  # marked peer id (telethon.utils.get_peer_id)
    kind: ChatKind
    title: str
    participants: int | None
    is_bot: bool
    is_self: bool


@dataclass(frozen=True)
class DialogInfo:
    """Диалог из списка чатов: чат, id и дата последнего сообщения (None — нет данных)."""

    chat: ChatInfo
    top_message_id: int | None
    last_date: datetime | None


@dataclass(frozen=True)
class PersonInfo:
    id: int
    first_name: str | None
    last_name: str | None
    username: str | None
    is_bot: bool


@dataclass(frozen=True)
class MessageInfo:
    chat_id: int
    message_id: int
    sender_id: int | None
    date: datetime
    text: str
    reply_to: int | None
    is_outgoing: bool
    media_type: str | None
    media_meta: dict[str, Any]


class FloodWait(Exception):  # noqa: N818 — имя задано планом
    """Telegram просит подождать."""

    def __init__(self, seconds: int) -> None:
        super().__init__(f"FloodWait: {seconds} с")
        self.seconds = seconds
