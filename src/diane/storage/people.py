"""PeopleRepo: строки для статистики, contact_stats, запуски задач по расписанию.

Тексты сообщений отсюда наружу не уходят: для статистики — только даты и направление.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import distinct_on, insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from diane.items import TYPE_LABELS
from diane.people.memory import Card, Kind, MemoryEpisode, MemoryInput
from diane.people.stats import Msg, Stats
from diane.people.weekly import PersonRow
from diane.reader.types import ChatKind, ChatMode
from diane.storage.models import (
    Chat,
    ContactStats,
    Episode,
    Item,
    JobRun,
    MemoryChat,
    MemoryPerson,
    Message,
    MessageMeta,
    Person,
)
from diane.views import PersonView

# (статистика, место по объёму, важный ли автоматически)
StatsRow = tuple[Stats, int, bool]


ASK_TYPES = ("request_to_me", "question_to_me")
GROUP_KINDS = (ChatKind.GROUP.value, ChatKind.SUPERGROUP.value)
OPEN_ITEMS_MAX = 15


def _dec(v: float | None) -> Decimal | None:
    return None if v is None else Decimal(str(v))


def _float(v: Decimal | None) -> float | None:
    return None if v is None else float(v)


def stats_from(cs: ContactStats) -> Stats:
    return Stats(
        msgs_7d=cs.msgs_7d,
        msgs_30d=cs.msgs_30d,
        msgs_prev90=cs.msgs_prev90,
        msgs_365d=cs.msgs_365d,
        out_365d=cs.out_365d,
        dialogs_365d=cs.dialogs_365d,
        median_gap_days=_float(cs.median_gap_days),
        started_by_me=_float(cs.started_by_me),
        last_contact_at=cs.last_contact_at,
        last_incoming_at=cs.last_incoming_at,
        last_outgoing_at=cs.last_outgoing_at,
        last_from_them=cs.last_from_them,
    )


def is_important(cs: ContactStats | None, label: str | None) -> bool:
    if label == "ignore":
        return False
    return label == "important" or (cs is not None and cs.important_auto)


class PeopleRepo:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def stats_rows(self, since: datetime) -> dict[int, list[Msg]]:
        """Даты и направление сообщений личных чатов (не выключенных, не ботов) с `since`.

        `messages` ∪ `message_meta`: одно сообщение из обеих таблиц — одна строка.
        """
        private = sa.and_(
            Chat.kind == ChatKind.PRIVATE.value,
            Chat.mode != ChatMode.OFF.value,
            sa.not_(Chat.is_bot),
        )
        live = (
            sa.select(Message.chat_id, Message.message_id, Message.date, Message.is_outgoing)
            .join(Chat, Chat.id == Message.chat_id)
            .where(private, Message.date >= since)
        )
        meta = (
            sa.select(
                MessageMeta.chat_id,
                MessageMeta.message_id,
                MessageMeta.date,
                MessageMeta.is_outgoing,
            )
            .join(Chat, Chat.id == MessageMeta.chat_id)
            .where(private, MessageMeta.date >= since)
        )
        both = sa.union(live, meta).subquery()
        out: dict[int, list[Msg]] = {}
        async with self._sf() as s:
            result = await s.execute(
                sa.select(both.c.chat_id, both.c.date, both.c.is_outgoing).ext(
                    distinct_on(both.c.chat_id, both.c.message_id)
                )
            )
            for chat_id, date, outgoing in result:
                out.setdefault(int(chat_id), []).append(Msg(date, bool(outgoing)))
        return out

    async def save_stats(self, rows: dict[int, StatsRow], now: datetime) -> None:
        """Заменяет contact_stats целиком: чатов, которых нет в `rows`, больше нет."""
        values = [
            {
                "chat_id": chat_id,
                "msgs_7d": st.msgs_7d,
                "msgs_30d": st.msgs_30d,
                "msgs_prev90": st.msgs_prev90,
                "msgs_365d": st.msgs_365d,
                "out_365d": st.out_365d,
                "dialogs_365d": st.dialogs_365d,
                "median_gap_days": _dec(st.median_gap_days),
                "started_by_me": _dec(st.started_by_me),
                "last_contact_at": st.last_contact_at,
                "last_incoming_at": st.last_incoming_at,
                "last_outgoing_at": st.last_outgoing_at,
                "last_from_them": st.last_from_them,
                "rank": rank,
                "important_auto": important,
                "computed_at": now,
            }
            for chat_id, (st, rank, important) in rows.items()
        ]
        async with self._sf() as s, s.begin():
            await s.execute(sa.delete(ContactStats))
            if values:
                await s.execute(insert(ContactStats).values(values))

    async def person_rows(self) -> list[PersonRow]:
        """Люди из contact_stats с метками и флагами для недельной сводки.

        `last_text_question` — в последнем входящем сообщении чата есть «?» (вычисляется
        в базе, текст наружу не выходит). `open_ask_item` — открыт пункт «просьба ко
        мне» или «вопрос мне».
        """
        last_in = (
            sa.select(Message.text)
            .where(
                Message.chat_id == ContactStats.chat_id,
                sa.not_(Message.is_outgoing),
                sa.not_(Message.deleted),
            )
            .order_by(Message.date.desc(), Message.message_id.desc())
            .limit(1)
            .correlate(ContactStats)
            .scalar_subquery()
        )
        ask = sa.exists().where(
            Item.chat_id == ContactStats.chat_id,
            Item.status == "open",
            Item.type.in_(ASK_TYPES),
        )
        stmt = (
            sa.select(
                ContactStats,
                Chat.title,
                Chat.is_bot,
                Person.label,
                Person.is_bot.label("person_bot"),
                sa.func.coalesce(last_in.contains("?"), False).label("question"),
                ask.label("ask"),
            )
            .join(Chat, Chat.id == ContactStats.chat_id)
            .outerjoin(Person, Person.id == ContactStats.chat_id)
        )
        async with self._sf() as s:
            rows: list[Any] = list(await s.execute(stmt))
        return [
            PersonRow(
                chat_id=cs.chat_id,
                name=title,
                label=label,
                is_bot=bool(chat_bot or person_bot),
                stats=stats_from(cs),
                important=is_important(cs, label),
                last_text_question=bool(question),
                open_ask_item=bool(ask_),
            )
            for cs, title, chat_bot, label, person_bot, question, ask_ in rows
        ]

    async def item_counts(self, today: date) -> tuple[int, int]:
        """Открытых пунктов и из них просроченных (срок раньше `today`)."""
        stmt = sa.select(
            sa.func.count(),
            sa.func.count().filter(Item.due_date < today),
        ).where(Item.status == "open")
        async with self._sf() as s:
            total, overdue = (await s.execute(stmt)).one()
        return int(total), int(overdue)

    async def memory_targets(self, limit: int, max_episodes: int) -> list[MemoryInput]:
        """Чаты, где есть разобранные эпизоды новее карточки: сначала важные люди, потом по
        числу новых эпизодов. Личный чат → карточка человека, группа → карточка группы.

        Не берём: выключенные чаты, ботов, людей с меткой «игнорировать».
        """
        mp, mc = MemoryPerson, MemoryChat
        is_private = Chat.kind == ChatKind.PRIVATE.value
        since = sa.case(
            (is_private, sa.func.coalesce(mp.last_episode_id, 0)),
            else_=sa.func.coalesce(mc.last_episode_id, 0),
        )
        stmt = (
            sa.select(
                Chat.id,
                Chat.kind,
                Chat.title,
                Person.label,
                sa.func.coalesce(ContactStats.important_auto, False),
                sa.func.count(Episode.id),
            )
            .join(Episode, Episode.chat_id == Chat.id)
            .outerjoin(mp, mp.person_id == Chat.id)
            .outerjoin(mc, mc.chat_id == Chat.id)
            .outerjoin(Person, Person.id == Chat.id)
            .outerjoin(ContactStats, ContactStats.chat_id == Chat.id)
            .where(
                Chat.kind.in_([ChatKind.PRIVATE.value, *GROUP_KINDS]),
                Chat.mode != ChatMode.OFF.value,
                sa.not_(Chat.is_bot),
                sa.not_(sa.func.coalesce(Person.is_bot, False)),
                sa.func.coalesce(Person.label, "") != "ignore",
                Episode.status == "analyzed",
                Episode.summary.is_not(None),
                Episode.id > since,
            )
            .group_by(Chat.id, Chat.kind, Chat.title, Person.label, ContactStats.important_auto)
        )
        async with self._sf() as s:
            rows: list[Any] = list(await s.execute(stmt))

        def priority(r: Any) -> tuple[int, int, int]:
            chat_id, kind, _, label, auto, count = r
            important = kind == ChatKind.PRIVATE.value and (label == "important" or auto)
            return (0 if important else 1, -count, chat_id)

        chosen = sorted(rows, key=priority)[:limit]
        return [await self._memory_input(r, max_episodes) for r in chosen]

    async def _memory_input(self, row: Any, max_episodes: int) -> MemoryInput:
        chat_id, chat_kind, title = row[0], row[1], row[2]
        kind: Kind = "person" if chat_kind == ChatKind.PRIVATE.value else "chat"
        table = MemoryPerson if kind == "person" else MemoryChat
        key = MemoryPerson.person_id if kind == "person" else MemoryChat.chat_id
        async with self._sf() as s:
            old = (
                await s.execute(
                    sa.select(table.card, table.version, table.last_episode_id).where(
                        key == chat_id
                    )
                )
            ).first()
            last_id = old.last_episode_id if old else 0
            eps = (
                await s.execute(
                    sa.select(
                        Episode.id,
                        Episode.end_at,
                        Episode.summary,
                        Episode.topics,
                        Episode.importance,
                    )
                    .where(
                        Episode.chat_id == chat_id,
                        Episode.status == "analyzed",
                        Episode.summary.is_not(None),
                        Episode.id > last_id,
                    )
                    .order_by(Episode.id.desc())
                    .limit(max_episodes)
                )
            ).all()
            items = (
                await s.execute(
                    sa.select(Item.type, Item.text, Item.due_date)
                    .where(Item.chat_id == chat_id, Item.status == "open")
                    .order_by(Item.created_at.desc(), Item.id.desc())
                    .limit(OPEN_ITEMS_MAX)
                )
            ).all()
        return MemoryInput(
            kind=kind,
            target_id=int(chat_id),
            name=title,
            old=Card.model_validate(old.card) if old else None,
            old_version=old.version if old else 0,
            episodes=[
                MemoryEpisode(
                    id=e.id,
                    at=e.end_at,
                    summary=e.summary or "",
                    topics=[str(t) for t in e.topics],
                    importance=e.importance or 0,
                )
                for e in reversed(eps)
            ],
            open_items=[
                f"{TYPE_LABELS.get(i.type, i.type)}: {i.text}"
                + (f", срок {i.due_date:%d.%m}" if i.due_date else "")
                for i in items
            ],
        )

    async def save_card(
        self,
        *,
        kind: Kind,
        target_id: int,
        card: Card,
        text: str,
        prompt_version: str,
        model: str,
        last_episode_id: int,
        version: int,
        now: datetime,
    ) -> None:
        values = {
            "card": card.model_dump(),
            "text": text,
            "version": version,
            "prompt_version": prompt_version,
            "model": model,
            "last_episode_id": last_episode_id,
            "updated_at": now,
        }
        if kind == "person":
            ins = insert(MemoryPerson).values(person_id=target_id, **values)
            stmt = ins.on_conflict_do_update(index_elements=[MemoryPerson.person_id], set_=values)
        else:
            ins = insert(MemoryChat).values(chat_id=target_id, **values)
            stmt = ins.on_conflict_do_update(index_elements=[MemoryChat.chat_id], set_=values)
        async with self._sf() as s, s.begin():
            await s.execute(stmt)

    async def card(self, kind: Kind, target_id: int) -> tuple[str, datetime] | None:
        """Текст карточки и когда обновлена."""
        if kind == "person":
            stmt = sa.select(MemoryPerson.text, MemoryPerson.updated_at).where(
                MemoryPerson.person_id == target_id
            )
        else:
            stmt = sa.select(MemoryChat.text, MemoryChat.updated_at).where(
                MemoryChat.chat_id == target_id
            )
        async with self._sf() as s:
            row = (await s.execute(stmt)).first()
        return None if row is None else (row.text, row.updated_at)

    def _person_select(self) -> Any:
        return (
            sa.select(
                Chat.id,
                Chat.title,
                Person.username,
                Person.label,
                ContactStats,
                MemoryPerson.text,
                MemoryPerson.updated_at,
            )
            .outerjoin(Person, Person.id == Chat.id)
            .outerjoin(ContactStats, ContactStats.chat_id == Chat.id)
            .outerjoin(MemoryPerson, MemoryPerson.person_id == Chat.id)
            .where(
                Chat.kind == ChatKind.PRIVATE.value,
                sa.not_(Chat.is_bot),
                sa.not_(sa.func.coalesce(Person.is_bot, False)),
            )
        )

    @staticmethod
    def _view(row: Any) -> PersonView:
        chat_id, title, username, label, cs, card, card_at = row
        return PersonView(
            chat_id=int(chat_id),
            name=title,
            username=username,
            label=label,
            important=is_important(cs, label),
            important_auto=bool(cs is not None and cs.important_auto),
            stats=stats_from(cs) if cs is not None else None,
            card_text=card,
            card_updated_at=card_at,
        )

    async def people_page(
        self, query: str | None, offset: int, limit: int
    ) -> tuple[list[PersonView], int]:
        """Без `query` — важные люди (без «игнорировать»), по последнему контакту.
        С `query` — все личные чаты, где имя содержит `query`."""
        base = self._person_select()
        if query:
            base = base.where(Chat.title.ilike(f"%{query}%"))
        else:
            label = sa.func.coalesce(Person.label, "")
            base = base.where(
                label != "ignore",
                sa.or_(label == "important", ContactStats.important_auto.is_(True)),
            )
        ordered = base.order_by(
            ContactStats.last_contact_at.desc().nulls_last(), Chat.title, Chat.id
        )
        count = sa.select(sa.func.count()).select_from(base.subquery())
        async with self._sf() as s:
            total = int((await s.execute(count)).scalar_one())
            rows = list(await s.execute(ordered.offset(offset).limit(limit)))
        return [self._view(r) for r in rows], total

    async def person(self, chat_id: int) -> PersonView | None:
        async with self._sf() as s:
            row = (await s.execute(self._person_select().where(Chat.id == chat_id))).first()
        return None if row is None else self._view(row)

    async def set_label(self, chat_id: int, label: str | None) -> PersonView | None:
        """Метка «важный» / «игнорировать» или None. Только для личных чатов. Строку
        people создаёт из названия чата, если человек ещё не писал."""
        if label not in ("important", "ignore", None):
            raise ValueError("метка: important, ignore или None")
        async with self._sf() as s, s.begin():
            chat = await s.get(Chat, chat_id)
            if chat is None or chat.kind != ChatKind.PRIVATE.value:
                return None
            ins = insert(Person).values(
                id=chat_id, first_name=chat.title, is_bot=chat.is_bot, label=label
            )
            await s.execute(
                ins.on_conflict_do_update(
                    index_elements=[Person.id],
                    set_={"label": ins.excluded.label, "updated_at": sa.func.now()},
                )
            )
        return await self.person(chat_id)

    async def last_slot(self, name: str) -> datetime | None:
        async with self._sf() as s:
            return (
                await s.execute(sa.select(JobRun.last_slot).where(JobRun.name == name))
            ).scalar_one_or_none()

    async def mark_run(self, name: str, slot: datetime, now: datetime) -> None:
        ins = insert(JobRun).values(name=name, last_slot=slot, finished_at=now)
        stmt = ins.on_conflict_do_update(
            index_elements=[JobRun.name],
            set_={"last_slot": ins.excluded.last_slot, "finished_at": ins.excluded.finished_at},
        )
        async with self._sf() as s, s.begin():
            await s.execute(stmt)
