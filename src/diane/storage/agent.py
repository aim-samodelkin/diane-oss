"""AgentRepo: данные для инструментов агента — эпизод, люди, справка, пункты; пересланные
сообщения и напоминания.

Тексты отсюда уходят только в ответы владельцу и в модель агента, не в логи. Выключенные
чаты и удалённые сообщения сюда не попадают, боты — тоже.
"""

from datetime import datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from diane.agent.types import (
    OWNER_AUTHOR,
    DraftContext,
    EpisodeDetail,
    EpisodeLine,
    ForwardItem,
    ForwardMatch,
    ItemRef,
    ItemTarget,
    PersonBrief,
    PersonRef,
)
from diane.reader.types import ChatKind, ChatMode
from diane.search.hybrid import SearchFilter
from diane.search.links import message_link
from diane.storage.items import to_view, view_stmt
from diane.storage.models import (
    Chat,
    ContactStats,
    Episode,
    Feedback,
    Item,
    MemoryChat,
    MemoryPerson,
    Message,
    Person,
)
from diane.storage.people import is_important, stats_from
from diane.storage.search import episode_columns, episode_filter, episode_hits
from diane.views import ItemView

UNKNOWN = "Неизвестный"
ACTIVE = ("open", "snoozed")
# Открытых пунктов в справке по человеку — не больше.
BRIEF_ITEMS = 10
# Образец стиля — исходящее сообщение владельца не короче и не длиннее стольких символов.
STYLE_MIN_CHARS = 5
STYLE_MAX_CHARS = 300
# Пересланное сообщение ищем по дате в пределах стольких секунд.
FORWARD_WINDOW = timedelta(seconds=2)
# Кандидатов на пересланное в окне даты — не больше (защита от странных данных).
FORWARD_CANDIDATES = 50
# Напоминаний за один круг — не больше.
REMIND_BATCH = 20


def _like(query: str) -> str:
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _people_ids() -> Any:
    """id людей: из `people` (писали в группах или личке) и личных чатов."""
    return sa.union(
        sa.select(Person.id.label("id")),
        sa.select(Chat.id.label("id")).where(Chat.kind == ChatKind.PRIVATE.value),
    ).subquery()


def _full_name(first: str | None, last: str | None) -> str:
    return " ".join(p for p in (first, last) if p)


def _who(r: Any, chat_id: int, kind: str, title: str) -> str:
    """Кто написал: «владелец» для исходящих, имя, у личного чата без имени — название чата."""
    if r.is_outgoing:
        return OWNER_AUTHOR
    name = _full_name(r.first_name, r.last_name) or r.username
    if name:
        return str(name)
    if kind == ChatKind.PRIVATE.value and r.sender_id in (None, chat_id):
        return str(title)
    return UNKNOWN


class AgentRepo:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def episode(self, episode_id: int, max_messages: int) -> EpisodeDetail | None:
        """Эпизод и его последние `max_messages` живых сообщений по порядку."""
        head = sa.select(
            Episode.id,
            Episode.chat_id,
            Chat.title,
            Chat.kind,
            Episode.start_at,
            Episode.end_at,
            Episode.summary,
        ).join(Chat, Chat.id == Episode.chat_id)
        lines = (
            sa.select(
                Message.message_id,
                Message.date,
                Message.is_outgoing,
                Message.sender_id,
                Message.text,
                Message.media_type,
                Person.first_name,
                Person.last_name,
                Person.username,
            )
            .outerjoin(Person, Person.id == Message.sender_id)
            .where(Message.episode_id == episode_id, Message.deleted.is_(False))
            .order_by(Message.date.desc(), Message.message_id.desc())
            .limit(max_messages)
        )
        async with self._sf() as s:
            ep = (
                await s.execute(
                    head.where(Episode.id == episode_id, Chat.mode != ChatMode.OFF.value)
                )
            ).first()
            if ep is None:
                return None
            rows = (await s.execute(lines)).all()

        return EpisodeDetail(
            id=ep.id,
            chat_id=ep.chat_id,
            chat_title=ep.title,
            chat_kind=ep.kind,
            start_at=ep.start_at,
            end_at=ep.end_at,
            summary=ep.summary,
            messages=[
                EpisodeLine(
                    message_id=r.message_id,
                    at=r.date,
                    who=_who(r, ep.chat_id, ep.kind, ep.title),
                    text=r.text or (f"[{r.media_type}]" if r.media_type else ""),
                    link=message_link(ep.chat_id, ep.kind, r.message_id),
                )
                for r in reversed(rows)
            ],
        )

    @staticmethod
    def _people_select(ids: Any) -> Any:
        """Люди из `_people_ids()`. Без ботов и выключенных личных чатов."""
        important = sa.case(
            (Person.label == "important", 0),
            (
                sa.and_(
                    sa.func.coalesce(Person.label, "") != "ignore",
                    ContactStats.important_auto.is_(True),
                ),
                0,
            ),
            else_=1,
        )
        return (
            sa.select(
                ids.c.id,
                Chat.title,
                Person.first_name,
                Person.last_name,
                Person.username,
                Person.label,
                ContactStats,
                MemoryPerson.text,
            )
            .select_from(ids)
            .outerjoin(Person, Person.id == ids.c.id)
            .outerjoin(Chat, sa.and_(Chat.id == ids.c.id, Chat.kind == ChatKind.PRIVATE.value))
            .outerjoin(ContactStats, ContactStats.chat_id == ids.c.id)
            .outerjoin(MemoryPerson, MemoryPerson.person_id == ids.c.id)
            .where(
                sa.not_(sa.func.coalesce(Person.is_bot, False)),
                sa.not_(sa.func.coalesce(Chat.is_bot, False)),
                sa.func.coalesce(Chat.mode, ChatMode.FULL.value) != ChatMode.OFF.value,
            )
            .order_by(
                important,
                ContactStats.last_contact_at.desc().nulls_last(),
                Chat.title,
                ids.c.id,
            )
        )

    @staticmethod
    def _ref(r: Any) -> PersonRef:
        cs = r.ContactStats
        name = r.title or _full_name(r.first_name, r.last_name) or r.username or str(r.id)
        return PersonRef(
            id=int(r.id),
            name=name,
            username=r.username,
            important=is_important(cs, r.label),
            last_contact_at=cs.last_contact_at if cs is not None else None,
        )

    async def find_people(self, query: str, limit: int) -> list[PersonRef]:
        """По имени, фамилии, username (можно с @) и названию личного чата, без учёта
        регистра. Сначала важные, потом по последнему контакту."""
        q = query.strip().lstrip("@").strip()
        if not q:
            return []
        pattern = _like(q)
        full = sa.func.concat_ws(" ", Person.first_name, Person.last_name)
        stmt = (
            self._people_select(_people_ids())
            .where(
                sa.or_(
                    *(
                        col.ilike(pattern, escape="\\")
                        for col in (
                            Chat.title,
                            Person.first_name,
                            Person.last_name,
                            Person.username,
                            full,
                        )
                    )
                )
            )
            .limit(limit)
        )
        async with self._sf() as s:
            rows = (await s.execute(stmt)).all()
        return [self._ref(r) for r in rows]

    async def person_brief(self, person_id: int, recent: int) -> PersonBrief | None:
        """Справка: карточка памяти, статистика, открытые пункты, последние эпизоды."""
        ids = _people_ids()
        stmt = self._people_select(ids).where(ids.c.id == person_id)
        async with self._sf() as s:
            row = (await s.execute(stmt)).first()
            if row is None:
                return None
            eps = (
                await s.execute(
                    sa.select(*episode_columns())
                    .join(Chat, Chat.id == Episode.chat_id)
                    .where(*episode_filter(SearchFilter(person_id=person_id)))
                    .order_by(Episode.end_at.desc(), Episode.id.desc())
                    .limit(recent)
                )
            ).all()
            hits = await episode_hits(s, eps, [0.0] * len(eps))
        cs = row.ContactStats
        return PersonBrief(
            person=self._ref(row),
            card_text=row.text,
            stats=stats_from(cs) if cs is not None else None,
            open_items=await self.items(person_id, None, None, BRIEF_ITEMS),
            recent=hits,
        )

    async def items(
        self, person_id: int | None, chat_id: int | None, types: list[str] | None, limit: int
    ) -> list[ItemRef]:
        """Открытые и отложенные пункты. Человек — пункты его личного чата и пункты про
        него в группах. Сначала со сроком (ближний первым), потом новые."""
        stmt = (
            sa.select(
                Item.id,
                Item.type,
                Item.text,
                Item.status,
                Chat.title,
                Item.due_date,
                Episode.end_at,
            )
            .join(Chat, Chat.id == Item.chat_id)
            .join(Episode, Episode.id == Item.episode_id)
            .where(Item.status.in_(ACTIVE), Chat.mode != ChatMode.OFF.value)
        )
        if person_id is not None:
            stmt = stmt.where(sa.or_(Item.chat_id == person_id, Item.person_id == person_id))
        if chat_id is not None:
            stmt = stmt.where(Item.chat_id == chat_id)
        if types is not None:
            stmt = stmt.where(Item.type.in_(types))
        stmt = stmt.order_by(
            Item.due_date.asc().nulls_last(), Episode.end_at.desc(), Item.id.desc()
        ).limit(limit)
        async with self._sf() as s:
            rows = (await s.execute(stmt)).all()
        return [
            ItemRef(
                id=r.id,
                type=r.type,
                text=r.text,
                status=r.status,
                chat_title=r.title,
                due_date=r.due_date,
                seen_at=r.end_at,
            )
            for r in rows
        ]

    async def item_target(self, item_id: int) -> ItemTarget | None:
        """Пункт, на который готовим ответ, и конец его эпизода."""
        stmt = (
            sa.select(
                Item.id,
                Item.type,
                Item.text,
                Item.status,
                Item.chat_id,
                Item.episode_id,
                Episode.end_at,
            )
            .join(Episode, Episode.id == Item.episode_id)
            .where(Item.id == item_id)
        )
        async with self._sf() as s:
            r = (await s.execute(stmt)).first()
        if r is None:
            return None
        return ItemTarget(r.id, r.type, r.text, r.status, r.chat_id, r.episode_id, r.end_at)

    async def draft_context(
        self, chat_id: int, before: datetime | None, messages: int, style: int
    ) -> DraftContext | None:
        """Данные чата для черновика: последние `messages` сообщений до `before` включительно,
        последние `style` исходящих владельца (5–300 символов) как образцы, карточка. Чата нет или
        он выключен — None. Удалённые сообщения не берём."""
        live = [Message.chat_id == chat_id, Message.deleted.is_(False)]
        if before is not None:
            live.append(Message.date <= before)
        lines = (
            sa.select(
                Message.message_id,
                Message.date,
                Message.is_outgoing,
                Message.sender_id,
                Message.text,
                Message.media_type,
                Person.first_name,
                Person.last_name,
                Person.username,
            )
            .outerjoin(Person, Person.id == Message.sender_id)
            .where(*live)
            .order_by(Message.date.desc(), Message.message_id.desc())
            .limit(messages)
        )
        samples = (
            sa.select(Message.text)
            .where(
                *live,
                Message.is_outgoing.is_(True),
                sa.func.char_length(Message.text).between(STYLE_MIN_CHARS, STYLE_MAX_CHARS),
            )
            .order_by(Message.date.desc(), Message.message_id.desc())
            .limit(style)
        )
        async with self._sf() as s:
            ch = (
                await s.execute(
                    sa.select(Chat.id, Chat.title, Chat.kind).where(
                        Chat.id == chat_id, Chat.mode != ChatMode.OFF.value
                    )
                )
            ).first()
            if ch is None:
                return None
            rows = (await s.execute(lines)).all()
            texts = list((await s.execute(samples)).scalars()) if style > 0 else []
            private = ch.kind == ChatKind.PRIVATE.value
            card = (
                await s.execute(
                    sa.select(MemoryPerson.text).where(MemoryPerson.person_id == chat_id)
                    if private
                    else sa.select(MemoryChat.text).where(MemoryChat.chat_id == chat_id)
                )
            ).scalar_one_or_none()
        out: list[EpisodeLine] = []
        for r in reversed(rows):
            text = r.text or (f"[{r.media_type}]" if r.media_type else "")
            if text:
                out.append(
                    EpisodeLine(
                        message_id=r.message_id,
                        at=r.date,
                        who=_who(r, ch.id, ch.kind, ch.title),
                        text=text,
                        link=message_link(ch.id, ch.kind, r.message_id),
                    )
                )
        return DraftContext(
            chat_title=ch.title,
            chat_kind=ch.kind,
            person_name=ch.title if private else None,
            messages=out,
            card_text=card,
            style=[str(t) for t in reversed(texts)],
        )

    async def bad_draft(self, item_id: int, now: datetime) -> bool:
        """«Плохой черновик» по пункту: строка feedback. Пункта нет — False."""
        async with self._sf() as s, s.begin():
            found = (
                await s.execute(sa.select(Item.id).where(Item.id == item_id))
            ).scalar_one_or_none()
            if found is None:
                return False
            s.add(Feedback(target_type="item", target_id=item_id, kind="bad_draft", created_at=now))
        return True

    async def match_forward(
        self, sender_id: int | None, from_owner: bool, at: datetime, text: str
    ) -> ForwardMatch | None:
        """Пересланное сообщение в сохранённой переписке: дата ±2 с, отправитель, текст после
        схлопывания пробелов. `from_owner` — сообщение владельца (`is_outgoing`), иначе — от
        `sender_id`. Отправитель неизвестен (канал, скрытый) или текста нет (медиа) — только
        если кандидат ровно один; и то и другое сразу — не ищем. Выключенные чаты и удалённые
        сообщения не берём."""
        want = " ".join(text.split())
        unknown = not from_owner and sender_id is None
        if unknown and not want:
            return None
        stmt = (
            sa.select(
                Message.chat_id,
                Message.message_id,
                Message.episode_id,
                Chat.title,
                Chat.kind,
                Message.is_outgoing,
                Message.date,
                Message.text,
            )
            .join(Chat, Chat.id == Message.chat_id)
            .where(
                Message.date.between(at - FORWARD_WINDOW, at + FORWARD_WINDOW),
                Message.deleted.is_(False),
                Chat.mode != ChatMode.OFF.value,
            )
            .order_by(Message.date, Message.chat_id, Message.message_id)
            .limit(FORWARD_CANDIDATES)
        )
        if from_owner:
            stmt = stmt.where(Message.is_outgoing.is_(True))
        elif sender_id is not None:
            stmt = stmt.where(Message.sender_id == sender_id, Message.is_outgoing.is_(False))
        async with self._sf() as s:
            rows = (await s.execute(stmt)).all()
        if unknown and len(rows) >= FORWARD_CANDIDATES:
            return None  # могли не увидеть всех кандидатов — «ровно один» не проверить
        found = [r for r in rows if " ".join((r.text or "").split()) == want]
        if not found or ((unknown or not want) and len(found) != 1):
            return None
        r = min(found, key=lambda r: (abs((r.date - at).total_seconds()), r.chat_id, r.message_id))
        return ForwardMatch(
            chat_id=r.chat_id,
            message_id=r.message_id,
            episode_id=r.episode_id,
            chat_title=r.title,
            chat_kind=r.kind,
            is_outgoing=r.is_outgoing,
            at=r.date,
        )

    @staticmethod
    def _forward_key(m: ForwardMatch) -> str:
        return f"fwd:{m.message_id}"

    @classmethod
    def _active_for(cls, m: ForwardMatch) -> Any:
        """Открытый или отложенный пункт из этого сообщения: заведённый пересылкой
        (`fwd:{id}`) или разбором (`source_message_id`). Пункт пересылки — первым, потом
        самый старый пункт разбора."""
        key = cls._forward_key(m)
        return (
            sa.select(Item.id)
            .where(
                Item.chat_id == m.chat_id,
                Item.status.in_(ACTIVE),
                sa.or_(Item.dedup_key == key, Item.source_message_id == m.message_id),
            )
            .order_by((Item.dedup_key == key).desc(), Item.id)
            .limit(1)
        )

    async def forward_item_id(self, m: ForwardMatch) -> int | None:
        """Пункт из этого пересланного сообщения, если уже есть (свой или от разбора)."""
        async with self._sf() as s:
            return (await s.execute(self._active_for(m))).scalar_one_or_none()

    async def create_forward_item(
        self, m: ForwardMatch, fi: ForwardItem, now: datetime, remind_at: datetime | None
    ) -> int:
        """Пункт из пересланного сообщения (`source='forward'`, ключ `fwd:{message_id}`).
        Уже есть открытый или отложенный пункт из этого сообщения (свой или от разбора) —
        его id, `fi` не трогаем. С `remind_at` пункт
        отложен до этого времени, напоминание ещё не отправлено. Человек — отправитель;
        для сообщения владельца в личном чате — собеседник, в группе — никто."""
        if m.episode_id is None:
            raise ValueError("сообщение ещё не в эпизоде")
        key = self._forward_key(m)
        remind = (
            {
                "status": "snoozed",
                "snoozed_until": remind_at,
                "remind_at": remind_at,
                "reminded_at": None,
                "updated_at": now,
            }
            if remind_at is not None
            else {}
        )
        existing = self._active_for(m)
        async with self._sf() as s, s.begin():
            found = (await s.execute(existing.with_for_update())).scalar_one_or_none()
            if found is None:
                person = await self._forward_person(s, m)
                try:
                    async with s.begin_nested():
                        found = (
                            await s.execute(
                                sa.insert(Item)
                                .values(
                                    {
                                        "type": fi.type,
                                        "text": fi.text,
                                        "chat_id": m.chat_id,
                                        "episode_id": m.episode_id,
                                        "source_message_id": m.message_id,
                                        "person_id": person,
                                        "due_date": fi.due_date,
                                        "due_text": fi.due_text,
                                        "status": "open",
                                        "dedup_key": key,
                                        "source": "forward",
                                        "created_at": now,
                                        "updated_at": now,
                                    }
                                    | remind
                                )
                                .returning(Item.id)
                            )
                        ).scalar_one()
                    return int(found)
                except IntegrityError:
                    # такой же пункт завели параллельно
                    found = (await s.execute(existing)).scalar_one()
            if remind:
                await s.execute(sa.update(Item).where(Item.id == found).values(**remind))
            return int(found)

    @staticmethod
    async def _forward_person(s: AsyncSession, m: ForwardMatch) -> int | None:
        private = m.chat_kind == ChatKind.PRIVATE.value
        if m.is_outgoing:
            return m.chat_id if private else None
        sender = (
            await s.execute(
                sa.select(Message.sender_id).where(
                    Message.chat_id == m.chat_id, Message.message_id == m.message_id
                )
            )
        ).scalar_one_or_none()
        if sender is None and private:
            return m.chat_id
        return None if sender is None else int(sender)

    async def due_reminders(self, now: datetime) -> list[ItemView]:
        """Пункты, о которых пора напомнить: `remind_at` наступил, напоминания ещё не было,
        пункт открыт или отложен. Раньше — первыми, не больше `REMIND_BATCH`."""
        stmt = (
            view_stmt()
            .where(
                Item.remind_at <= now,
                Item.reminded_at.is_(None),
                Item.status.in_(ACTIVE),
            )
            .order_by(Item.remind_at, Item.id)
            .limit(REMIND_BATCH)
        )
        async with self._sf() as s:
            return [to_view(*r) for r in await s.execute(stmt)]

    async def mark_reminded(self, item_id: int, now: datetime, seen: datetime | None) -> None:
        """Напоминание отправлено: больше по этому `remind_at` не шлём. `seen` — `remind_at`,
        который прочитал `due_reminders`: если владелец успел сдвинуть напоминание («Отложить»),
        строка не совпадёт и новое время останется."""
        if seen is None:
            return
        stmt = (
            sa.update(Item)
            .where(Item.id == item_id, Item.remind_at == seen, Item.reminded_at.is_(None))
            .values(reminded_at=now)
        )
        async with self._sf() as s, s.begin():
            await s.execute(stmt)
