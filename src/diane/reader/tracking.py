"""Правила отслеживания чатов (спека, раздел 7)."""

from collections.abc import Collection

from diane.reader.types import ChatInfo, ChatKind, ChatMode


def classify(
    chat: ChatInfo, max_group_size: int, excluded: Collection[int] = frozenset()
) -> ChatMode:
    """Режим чата: личные — full; малые группы — mentions; остальное — off.

    `excluded` — id служебных чатов Telegram (777000 — коды входа): всегда off.
    """
    if chat.id in excluded:
        return ChatMode.OFF
    if chat.kind is ChatKind.PRIVATE:
        return ChatMode.OFF if chat.is_bot or chat.is_self else ChatMode.FULL
    if chat.kind is ChatKind.CHANNEL:
        return ChatMode.OFF
    if chat.participants is None or chat.participants > max_group_size:
        return ChatMode.OFF
    return ChatMode.MENTIONS
