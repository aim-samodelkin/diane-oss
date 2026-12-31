"""Данные одного дела для пояснения. Запрос модели выполняется вне транзакции."""

from datetime import datetime
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from diane.config import Settings
from diane.processing.cards import TASK, CardInput
from diane.storage.models import Chat, Item, LLMCall, Message, MessageEdit, Person

_ACTIVE = ("open", "snoozed")


def _eligible() -> sa.ColumnElement[bool]:
    return sa.and_(
        Item.status.in_(_ACTIVE),
        sa.exists().where(
            Chat.id == Item.chat_id,
            Chat.mode != "off",
            sa.or_(
                Chat.kind != "private",
                ~sa.exists().where(Person.id == Chat.id, Person.label == "ignore"),
            ),
        ),
        sa.exists().where(
            Message.chat_id == Item.chat_id,
            Message.message_id == Item.source_message_id,
            ~Message.deleted,
        ),
    )


def _new_messages(after: datetime | sa.ColumnElement[datetime | None]) -> sa.ColumnElement[bool]:
    return sa.exists().where(Message.chat_id == Item.chat_id, Message.date > after)


def _edits(after: datetime | sa.ColumnElement[datetime | None]) -> sa.ColumnElement[bool]:
    return sa.or_(
        sa.exists().where(Message.chat_id == Item.chat_id, Message.deleted_at > after),
        sa.exists().where(MessageEdit.chat_id == Item.chat_id, MessageEdit.edited_at > after),
    )


class CardRepo:
    def __init__(self, sf: async_sessionmaker[AsyncSession]) -> None:
        self._sf = sf

    async def pending(
        self, now: datetime, day: datetime, batch: int, max_per_day: int
    ) -> list[int]:
        async with self._sf() as s, s.begin():
            # Не показывать старый вывод о том, что ответа нет, пока готовится новый.
            await s.execute(
                sa.update(Item)
                .where(
                    Item.explanation.is_not(None),
                    sa.or_(~_eligible(), _edits(Item.card_checked_at.expression)),
                )
                .values(explanation=None)
            )
            # До пересчёта оставляем предысторию, если исходные сообщения не менялись.
            pending = Item.explanation["reason"].astext == ""
            await s.execute(
                sa.update(Item)
                .where(
                    Item.explanation.is_not(None),
                    ~pending,
                    _new_messages(Item.card_checked_at.expression),
                )
                .values(
                    explanation=sa.func.jsonb_build_object(
                        "context", Item.explanation["context"].astext, "follow_up", "", "reason", ""
                    )
                )
            )
            used = await s.scalar(
                sa.select(sa.func.count()).where(LLMCall.task == TASK, LLMCall.created_at >= day)
            )
            limit = min(batch, max_per_day - int(used or 0))
            if limit <= 0:
                return []
            result = await s.scalars(
                sa.select(Item.id)
                .where(
                    _eligible(),
                    sa.or_(Item.explanation.is_(None), pending),
                    sa.or_(Item.card_retry_at.is_(None), Item.card_retry_at <= now),
                )
                .order_by(
                    Item.card_retry_at.asc().nulls_first(), Item.in_focus.desc(), Item.id.desc()
                )
                .limit(limit)
            )
            return list(result)

    async def load(self, key: int, s: Settings) -> CardInput | None:
        async with self._sf() as db:
            it = await db.scalar(sa.select(Item).where(Item.id == key, _eligible()))
            if it is None or it.source_message_id is None:
                return None
            origin = await db.get(Message, (it.chat_id, it.source_message_id))
            if origin is None or origin.deleted:
                return None
            chat = await db.get(Chat, it.chat_id)
            if not chat or chat.mode == "off":
                return None
            # Берём начало, прямые ответы и конец. Не грузим весь чат в память.
            size = s.item_card_messages
            edge = sa.tuple_(origin.date, origin.message_id)
            position = sa.tuple_(Message.date, Message.message_id)
            base = sa.select(Message).where(Message.chat_id == it.chat_id, ~Message.deleted)
            desc = (Message.date.desc(), Message.message_id.desc())
            before = list(
                await db.scalars(base.where(position < edge).order_by(*desc).limit(size // 8))
            )
            later = base.where(position > edge)
            head = list(
                await db.scalars(later.order_by(Message.date, Message.message_id).limit(size // 4))
            )
            direct = list(
                await db.scalars(
                    later.where(Message.reply_to == origin.message_id)
                    .order_by(*desc)
                    .limit(size // 4)
                )
            )
            tail = list(await db.scalars(later.order_by(*desc).limit(size)))
            selected = {m.message_id: m for m in [origin, *before, *head, *direct, *tail]}
            keep = list(selected.values())[:size]
            partial = len(selected) > size
            people = await db.scalars(
                sa.select(Person).where(Person.id.in_([m.sender_id for m in keep if m.sender_id]))
            )
            names = {p.id: p.first_name for p in people if p.first_name}
            tz = ZoneInfo(s.timezone)
            speakers: dict[int | None, str] = {}
            messages = []
            for m in sorted(keep, key=lambda x: (x.date, x.message_id)):
                author = "я"
                if not m.is_outgoing:
                    author = speakers.setdefault(m.sender_id, f"участник {len(speakers) + 1}")
                    name = names.get(m.sender_id) if m.sender_id else None
                    if not name and chat.kind == "private":
                        name = chat.title
                    if name:
                        author += " " + name
                text = m.text or ""
                if len(text) > s.item_card_chars:
                    partial = True
                    text = text[: s.item_card_chars] + "…"
                messages.append(
                    (
                        m.message_id,
                        m.date.astimezone(tz).strftime("%d.%m.%Y %H:%M"),
                        author,
                        m.reply_to,
                        m.media_type,
                        text,
                    )
                )
            return CardInput(
                key,
                it.episode_id,
                it.text,
                origin.message_id,
                messages,
                partial,
                it.due_date.isoformat() if it.due_date else None,
            )

    async def save(
        self, key: int, card: dict[str, str] | None, now: datetime, retry: datetime
    ) -> bool:
        async with self._sf() as s, s.begin():
            # Не записывать результат, если пришёл ответ или владелец убрал пункт.
            result = await s.scalar(
                sa.update(Item)
                .where(
                    Item.id == key,
                    _eligible(),
                    ~_edits(now),
                    ~_new_messages(now),
                    sa.or_(Item.card_checked_at.is_(None), Item.card_checked_at < now),
                )
                .values(explanation=card, card_checked_at=now, card_retry_at=retry)
                .returning(Item.id)
            )
            return result is not None
