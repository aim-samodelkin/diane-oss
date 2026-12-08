"""Фейки для тестов бота: сессия Bot API без сети, апдейты, хранилище пунктов."""

from collections.abc import AsyncGenerator
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import EditMessageText, SendMessage, TelegramMethod
from aiogram.methods.base import TelegramType
from aiogram.types import (
    CallbackQuery,
    Chat,
    InlineKeyboardMarkup,
    Message,
    MessageOrigin,
    MessageOriginHiddenUser,
    Update,
    User,
)

from diane.items import ItemAction, next_status
from diane.storage.items import ActionResult
from diane.views import ChatView, ItemView, PersonView

OWNER = 1001
STRANGER = 999
NOW = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)


class FakeSession(BaseSession):
    """Пишет вызовы Bot API в список. sendMessage и editMessageText отвечают сообщением."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[TelegramMethod[Any]] = []
        self.deleted: set[int] = set()  # сообщения, которые Алекс удалил

    async def close(self) -> None:
        return None

    async def make_request(
        self, bot: Bot, method: TelegramMethod[TelegramType], timeout: int | None = None
    ) -> TelegramType:
        self.calls.append(method)
        if isinstance(method, EditMessageText) and method.message_id in self.deleted:
            raise TelegramBadRequest(method, "Bad Request: message to edit not found")
        if isinstance(method, SendMessage | EditMessageText):
            chat_id = method.chat_id if isinstance(method.chat_id, int) else OWNER
            msg = Message(
                message_id=len(self.calls) + 100,
                date=NOW,
                chat=Chat(id=chat_id, type="private"),
                text=method.text,
            )
            return msg.as_(bot)  # type: ignore[return-value]
        return True  # type: ignore[return-value]

    async def stream_content(  # type: ignore[override]
        self, *args: Any, **kwargs: Any
    ) -> AsyncGenerator[bytes, None]:
        yield b""

    def of(self, kind: type[Any]) -> list[Any]:
        return [c for c in self.calls if isinstance(c, kind)]


def make_bot() -> tuple[Bot, FakeSession]:
    session = FakeSession()
    return Bot("42:TEST-token", session=session), session


def _user(uid: int) -> User:
    return User(id=uid, is_bot=False, first_name="Тест")


def message_update(text: str, uid: int = OWNER, chat_type: str = "private") -> Update:
    chat_id = uid if chat_type == "private" else -500
    msg = Message(
        message_id=1,
        date=NOW,
        chat=Chat(id=chat_id, type=chat_type),
        from_user=_user(uid),
        text=text,
    )
    return Update(update_id=1, message=msg)


def forwarded(
    text: str | None,
    uid: int = OWNER,
    origin: MessageOrigin | None = None,
    caption: bool = False,
    media_group_id: str | None = None,
    message_id: int = 2,
) -> Message:
    """Пересланное Алексом сообщение (по умолчанию отправитель скрыт). `caption` — текст в
    подписи к медиа; `text=None` — медиа без подписи."""
    return Message(
        message_id=message_id,
        date=NOW,
        chat=Chat(id=uid, type="private"),
        from_user=_user(uid),
        text=None if caption else text,
        caption=text if caption else None,
        media_group_id=media_group_id,
        forward_origin=origin or MessageOriginHiddenUser(date=NOW, sender_user_name="Кто-то"),
    )


def forward_update(
    text: str | None,
    uid: int = OWNER,
    origin: MessageOrigin | None = None,
    caption: bool = False,
    media_group_id: str | None = None,
    message_id: int = 2,
) -> Update:
    return Update(
        update_id=3,
        message=forwarded(text, uid, origin, caption, media_group_id, message_id),
    )


def callback_update(
    data: str,
    uid: int = OWNER,
    markup: InlineKeyboardMarkup | None = None,
    reply_to: Message | None = None,
) -> Update:
    """Нажатие кнопки под сообщением бота 7. `reply_to` — на что это сообщение отвечает."""
    msg = Message(
        message_id=7,
        date=NOW,
        chat=Chat(id=uid, type="private"),
        text="старое",
        reply_markup=markup,
        reply_to_message=reply_to,
    )
    cb = CallbackQuery(id="cb1", from_user=_user(uid), chat_instance="ci", message=msg, data=data)
    return Update(update_id=2, callback_query=cb)


class FakeItems:
    """ItemsRepo в памяти."""

    def __init__(self, items: list[ItemView] | None = None) -> None:
        self.items = {v.id: v for v in items or []}
        self.applied: list[tuple[int, ItemAction, int | None]] = []
        self.conflict_on_undo = False
        self.chat_views = {c.id: c for c in [ChatView(-5, "group", "Работа", "full", 3)]}
        self.modes: list[tuple[int, str]] = []
        self.pages: list[tuple[list[str], int, int]] = []

    async def get(self, item_id: int) -> ItemView | None:
        return self.items.get(item_id)

    async def apply(
        self, item_id: int, action: ItemAction, now: datetime, snooze_days: int | None = None
    ) -> ActionResult:
        self.applied.append((item_id, action, snooze_days))
        v = self.items.get(item_id)
        if v is None:
            return ActionResult(None, False)
        if action is ItemAction.UNDO and self.conflict_on_undo:
            return ActionResult(v, False, conflict=True)
        status = next_status(v.status, action)
        if status is None:
            return ActionResult(v, False)
        v = replace(v, status=status, closed_by="wrong" if action is ItemAction.WRONG else None)
        self.items[item_id] = v
        return ActionResult(v, True)

    async def page(self, types: list[str], offset: int, limit: int) -> tuple[list[ItemView], int]:
        self.pages.append((types, offset, limit))
        found = [v for v in self.items.values() if v.type in types]
        return found[offset : offset + limit], len(found)

    async def chats(
        self, query: str | None, since: datetime, offset: int, limit: int
    ) -> tuple[list[ChatView], int]:
        views = list(self.chat_views.values())
        return views[offset : offset + limit], len(views)

    async def chat(self, chat_id: int, since: datetime) -> ChatView | None:
        return self.chat_views.get(chat_id)

    async def set_chat_mode(self, chat_id: int, mode: str) -> ChatView | None:
        c = self.chat_views.get(chat_id)
        if c is None:
            return None
        if c.kind == "private" and mode == "mentions":
            raise ValueError("нет режима")
        self.modes.append((chat_id, mode))
        c = replace(c, mode=mode)
        self.chat_views[chat_id] = c
        return c


class FakePeopleView:
    """PeopleRepo для бота в памяти: список, карточка, метки."""

    def __init__(self, views: list[PersonView] | None = None) -> None:
        self.views = {v.chat_id: v for v in views or []}
        self.labels: list[tuple[int, str | None]] = []
        self.queries: list[str | None] = []
        self.cards: dict[tuple[str, int], tuple[str, datetime]] = {}

    async def card(self, kind: str, target_id: int) -> tuple[str, datetime] | None:
        return self.cards.get((kind, target_id))

    async def people_page(
        self, query: str | None, offset: int, limit: int
    ) -> tuple[list[PersonView], int]:
        self.queries.append(query)
        found = [
            v
            for v in self.views.values()
            if (query.lower() in v.name.lower() if query else v.important)
        ]
        return found[offset : offset + limit], len(found)

    async def person(self, chat_id: int) -> PersonView | None:
        return self.views.get(chat_id)

    async def set_label(self, chat_id: int, label: str | None) -> PersonView | None:
        v = self.views.get(chat_id)
        if v is None:
            return None
        self.labels.append((chat_id, label))
        v = replace(v, label=label)
        self.views[chat_id] = v
        return v
