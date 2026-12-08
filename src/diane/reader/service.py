"""ReaderService: события Telegram (новое, правка, удаление) -> вызовы Repo.

Тексты сообщений в логи не пишем: только chat_id, message_id и счётчики.
"""

import logging
from collections.abc import Collection
from dataclasses import replace
from datetime import datetime
from typing import Protocol

from diane.reader.tracking import classify
from diane.reader.types import ChatInfo, ChatMode, MessageInfo, PersonInfo

log = logging.getLogger(__name__)


class ReaderRepo(Protocol):
    """Методы Repo, которые нужны читателю. Repo и FakeRepo их реализуют."""

    async def upsert_chat(self, chat: ChatInfo, mode: ChatMode) -> ChatMode: ...

    async def get_chat_mode(self, chat_id: int) -> ChatMode | None: ...

    async def known_chat_sizes(self) -> dict[int, int | None]: ...

    async def max_message_ids(self) -> dict[int, int]: ...

    async def upsert_person(self, p: PersonInfo) -> None: ...

    async def save_message(self, m: MessageInfo) -> bool: ...

    async def apply_edit(self, m: MessageInfo, edited_at: datetime) -> None: ...

    async def mark_deleted(
        self, message_ids: list[int], chat_id: int | None, at: datetime
    ) -> int: ...


class ReaderService:
    def __init__(
        self,
        repo: ReaderRepo,
        self_id: int,
        max_group_size: int,
        excluded_ids: Collection[int] = frozenset(),
    ) -> None:
        self._repo = repo
        self._self_id = self_id
        self._max_group_size = max_group_size
        self._excluded = frozenset(excluded_ids)
        self._modes: dict[int, ChatMode] = {}

    async def known_mode(self, chat_id: int) -> ChatMode | None:
        """Режим чата из кэша или базы; None, если чата ещё нет.

        Исключённые чаты (служебные Telegram) — всегда off, что бы ни было в базе.
        """
        if chat_id in self._excluded:
            return ChatMode.OFF
        mode = self._modes.get(chat_id)
        if mode is None:
            mode = await self._repo.get_chat_mode(chat_id)
            if mode is not None:
                self._modes[chat_id] = mode
        return mode

    def refresh_modes(self, changed: dict[int, ChatMode]) -> None:
        """Новые режимы чатов из базы (владелец переключил в боте). Исключённые остаются off."""
        for chat_id, mode in changed.items():
            if chat_id not in self._excluded:
                self._modes[chat_id] = mode

    async def sync_chat(self, chat: ChatInfo) -> ChatMode:
        """Создаёт или обновляет чат с режимом по правилам; ручной режим не меняется."""
        mode = await self._repo.upsert_chat(
            chat, classify(chat, self._max_group_size, self._excluded)
        )
        if chat.id in self._excluded:
            mode = ChatMode.OFF  # ручной режим в базе исключение не отменяет
        self._modes[chat.id] = mode
        return mode

    def _with_sender(self, msg: MessageInfo) -> MessageInfo:
        if msg.is_outgoing and msg.sender_id is None:
            return replace(msg, sender_id=self._self_id)
        return msg

    async def on_new_message(
        self, chat: ChatInfo, sender: PersonInfo | None, msg: MessageInfo
    ) -> bool:
        """True, если сообщение сохранено как новое."""
        mode = await self.known_mode(chat.id)
        if mode is None:
            mode = await self.sync_chat(chat)
            log.info("новый чат: chat_id=%s режим=%s", chat.id, mode.value)
        if mode is ChatMode.OFF:
            return False
        if sender is not None:
            await self._repo.upsert_person(sender)
        saved = await self._repo.save_message(self._with_sender(msg))
        log.info("сообщение: chat_id=%s message_id=%s новое=%s", msg.chat_id, msg.message_id, saved)
        return saved

    async def on_edit(self, chat_id: int, msg: MessageInfo, edited_at: datetime) -> None:
        mode = await self.known_mode(chat_id)
        if mode is None or mode is ChatMode.OFF:
            return
        await self._repo.apply_edit(self._with_sender(msg), edited_at)
        log.info("правка: chat_id=%s message_id=%s", msg.chat_id, msg.message_id)

    async def on_delete(self, message_ids: list[int], chat_id: int | None, at: datetime) -> int:
        count = await self._repo.mark_deleted(message_ids, chat_id, at)
        log.info("удаление: chat_id=%s получено=%s помечено=%s", chat_id, len(message_ids), count)
        return count
