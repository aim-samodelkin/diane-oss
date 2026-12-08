"""Бот отвечает только владельцу: апдейты не от него и не из личного чата с ним отбрасываются.

Стоит снаружи всех хендлеров (outer-middleware на `update`), поэтому чужой апдейт не
доходит ни до базы, ни до Bot API. В лог — только user_id и тип апдейта.
"""

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import Chat, TelegramObject, Update, User

log = logging.getLogger(__name__)


class OwnerOnly(BaseMiddleware):
    def __init__(self, owner_id: int) -> None:
        self._owner_id = owner_id

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user: User | None = data.get("event_from_user")
        chat: Chat | None = data.get("event_chat")
        if (
            user is not None
            and user.id == self._owner_id
            and chat is not None
            and chat.type == "private"
            and chat.id == self._owner_id
        ):
            return await handler(event, data)
        kind = event.event_type if isinstance(event, Update) else type(event).__name__
        log.info("чужой апдейт: user_id=%s тип=%s", user.id if user else None, kind)
        return None
