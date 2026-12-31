"""MiniAppRepo: чтение для Mini App — пункт с контекстом, сообщения чата.

Тексты переписки возвращаем только для показа владельцу. В логи их не пишем.
"""

from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from diane.miniapp.links import message_link
from diane.miniapp.views import (
    EpisodeView,
    ItemDetail,
    MessageView,
    PersonView,
    ReportView,
    SearchHit,
)
from diane.storage.items import to_view, view_stmt
from diane.storage.models import (
    Chat,
    ContactStats,
    DailyReport,
    Episode,
    Item,
    Message,
    MessageMeta,
    Person,
)
from diane.views import ItemView

Direction = Literal["before", "after", "around"]
EPISODE_MESSAGES_MAX = 500


def _name(p: Person | None) -> str | None:
    if p is None:
        return None
    name = " ".join(x for x in (p.first_name, p.last_name) if x)
    return name or (f"@{p.username}" if p.username else None)


def _msg_stmt() -> sa.Select[Message, Person]:
    return sa.select(Message, Person).outerjoin(Person, Person.id == Message.sender_id)


def _msg_view(m: Message, p: Person | None) -> MessageView:
    return MessageView(
        chat_id=m.chat_id,
        message_id=m.message_id,
        date=m.date,
        sender_name=None if m.is_outgoing else _name(p),
        outgoing=m.is_outgoing,
        text=m.text,
        reply_to=m.reply_to,
        media_type=m.media_type,
        edited=m.edited,
        deleted=m.deleted,
    )


_ORDER = (Message.date, Message.message_id)

# Найденные слова в сниппете — между управляющими символами: их нет в тексте,
# фронт превращает их в <mark>, всё остальное выводит как текст.
MARK_START, MARK_STOP = "\x02", "\x03"
_HEADLINE = (
    f"StartSel={MARK_START}, StopSel={MARK_STOP}, MaxWords=30, MinWords=12, "
    'ShortWord=2, MaxFragments=2, FragmentDelimiter=" … "'
)


REPORT_KINDS = ("daily", "weekly")


def _scope(chat_id: int | None, person_id: int | None) -> list[sa.ColumnElement[bool]]:
    """Фильтр пунктов по чату и человеку. Личный чат человека имеет его id."""
    where: list[sa.ColumnElement[bool]] = []
    if chat_id is not None:
        where.append(Item.chat_id == chat_id)
    if person_id is not None:
        where.append(sa.or_(Item.chat_id == person_id, Item.person_id == person_id))
    return where


class MiniAppRepo:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def _episode(self, s: AsyncSession, episode_id: int) -> EpisodeView | None:
        ep = await s.get(Episode, episode_id)
        if ep is None:
            return None
        rows = await s.execute(
            _msg_stmt()
            .where(Message.episode_id == episode_id)
            .order_by(*_ORDER)
            .limit(EPISODE_MESSAGES_MAX)
        )
        return EpisodeView(
            id=ep.id,
            chat_id=ep.chat_id,
            start_at=ep.start_at,
            end_at=ep.end_at,
            message_count=ep.message_count,
            summary=ep.summary,
            importance=ep.importance,
            importance_reason=ep.importance_reason,
            messages=[_msg_view(m, p) for m, p in rows],
        )

    async def episode(self, episode_id: int) -> EpisodeView | None:
        """Эпизод с сообщениями (до EPISODE_MESSAGES_MAX) — для API агентов."""
        async with self._sf() as s:
            return await self._episode(s, episode_id)

    async def item_detail(self, item_id: int) -> ItemDetail | None:
        """Пункт, его эпизод с сообщениями, эпизод-подсказка «похоже, сделано», ссылка."""
        async with self._sf() as s:
            row = (
                await s.execute(
                    sa.select(Item, Chat, Episode.end_at)
                    .join(Chat, Chat.id == Item.chat_id)
                    .join(Episode, Episode.id == Item.episode_id)
                    .where(Item.id == item_id)
                )
            ).first()
            if row is None:
                return None
            item, chat, seen_at = row
            episode = await self._episode(s, item.episode_id)
            if episode is None:
                return None
            done = (
                await self._episode(s, item.suggested_done_episode_id)
                if item.suggested_done_episode_id is not None
                else None
            )
            person = await s.get(Person, item.person_id) if item.person_id is not None else None
            username = None
            if chat.kind == "private":
                peer = await s.get(Person, chat.id)
                username = peer.username if peer is not None else None
            first = episode.messages[0].message_id if episode.messages else None
        return ItemDetail(
            item=to_view(item, chat.title, seen_at),
            chat_kind=chat.kind,
            person_name=_name(person),
            episode=episode,
            source_message_id=item.source_message_id,
            done_episode=done,
            link=message_link(chat.kind, chat.id, item.source_message_id or first, username),
        )

    async def items(
        self,
        types: Sequence[str] | None,
        closed: bool,
        chat_id: int | None,
        offset: int,
        limit: int,
        person_id: int | None = None,
        archived: bool = False,
    ) -> tuple[list[ItemView], int]:
        """Пункты списка. Открытые (open, snoozed): сначала с ближним сроком, потом новые.
        Закрытые (done, cancelled): недавно закрытые первыми. `types` None — все типы.
        `person_id` — пункты с человеком: из его личного чата и где он участник."""
        statuses: tuple[str, ...] = ("done", "cancelled") if closed else ("open", "snoozed")
        if archived:
            statuses = ("archived",)
        where = [Item.status.in_(statuses), *_scope(chat_id, person_id)]
        if types is not None:
            where.append(Item.type.in_(list(types)))
        order = (
            (Item.created_at.desc(), Item.id.desc())
            if archived
            else (Item.closed_at.desc().nulls_last(), Item.id.desc())
            if closed
            else (Item.due_date.asc().nulls_last(), Item.created_at.desc(), Item.id.desc())
        )
        stmt = view_stmt().where(*where).order_by(*order).offset(offset).limit(limit)
        async with self._sf() as s:
            views = [to_view(i, title, seen) for i, title, seen in await s.execute(stmt)]
            total = (await s.execute(sa.select(sa.func.count()).where(*where))).scalar_one()
        return views, int(total)

    async def priorities(
        self,
        tab: Literal["focus", "unanswered"],
        now: datetime,
        recent: timedelta,
        due_days: int,
        chat_id: int | None,
        person_id: int | None,
        offset: int,
        limit: int,
    ) -> tuple[list[ItemView], int]:
        """На старте показываем актуальные дела. Старые вопросы без ответа доступны отдельно."""
        where = [Item.status == "open", *_scope(chat_id, person_id)]
        src = aliased(Message)

        def no_follow_up(*, outgoing: bool) -> sa.ColumnElement[bool]:
            return sa.and_(
                Chat.kind == "private",
                sa.exists().where(
                    src.chat_id == Item.chat_id,
                    src.message_id == Item.source_message_id,
                    ~src.deleted,
                    src.is_outgoing.is_(outgoing),
                    ~sa.exists().where(
                        Message.chat_id == src.chat_id,
                        Message.is_outgoing,
                        ~Message.deleted,
                        sa.tuple_(Message.date, Message.message_id)
                        > sa.tuple_(src.date, src.message_id),
                    ),
                ),
            )

        if tab == "unanswered":
            where.extend(
                [Item.type.in_(("request_to_me", "question_to_me")), no_follow_up(outgoing=False)]
            )
        else:
            last = aliased(Episode)
            since = now - recent
            active = sa.or_(
                Episode.end_at >= since,
                sa.exists().where(last.id == Item.last_seen_episode_id, last.end_at >= since),
            )
            where.append(
                sa.or_(
                    sa.and_(
                        Item.type == "promise_mine",
                        Item.due_date < now.date(),
                        no_follow_up(outgoing=True),
                    ),
                    Item.in_focus,
                    Item.source == "forward",
                    Item.remind_at.is_not(None),
                    Item.snoozed_until >= since,
                    Item.due_date.between(now.date(), now.date() + timedelta(days=due_days)),
                    sa.and_(
                        Item.type.in_(
                            ("promise_mine", "request_to_me", "question_to_me", "deadline")
                        ),
                        Item.suggested_done_episode_id.is_(None),
                        sa.or_(
                            active,
                            Item.due_date.between(since.date(), now.date()),
                            sa.and_(Item.due_date < now.date(), Episode.importance == 3),
                        ),
                    ),
                )
            )
        base = view_stmt().where(*where)
        stmt = (
            base.order_by(Item.due_date.asc().nulls_last(), Episode.end_at.desc(), Item.id.desc())
            .offset(offset)
            .limit(limit)
        )
        async with self._sf() as s:
            views = [to_view(*r) for r in await s.execute(stmt)]
            total = await s.scalar(
                sa.select(sa.func.count()).select_from(base.with_only_columns(Item.id).subquery())
            )
        return views, int(total or 0)

    async def open_counts(
        self, chat_id: int | None, person_id: int | None, today: date
    ) -> dict[str, tuple[int, int, int]]:
        """Открытые пункты по типам: (всего, просрочено, на сегодня). Отложенные входят
        во «всего», но не в просроченные и сегодняшние. Типы без пунктов не попадают в ответ."""
        live = Item.status == "open"
        stmt = (
            sa.select(
                Item.type,
                sa.func.count(),
                sa.func.count().filter(live, Item.due_date < today),
                sa.func.count().filter(live, Item.due_date == today),
            )
            .where(Item.status.in_(("open", "snoozed")), *_scope(chat_id, person_id))
            .group_by(Item.type)
        )
        async with self._sf() as s:
            rows = await s.execute(stmt)
            return {t: (int(n), int(late), int(now)) for t, n, late, now in rows}

    async def messages(
        self, chat_id: int, anchor: int | None, direction: Direction, limit: int
    ) -> list[MessageView]:
        """Сообщения чата по возрастанию. Без `anchor` — последние `limit`.

        before/after — строго до или после `anchor`; around — `anchor` посередине.
        Нет такого `anchor` в чате — пусто.
        """
        async with self._sf() as s:
            base = _msg_stmt().where(Message.chat_id == chat_id)
            if anchor is None:
                rows = await s.execute(base.order_by(*(c.desc() for c in _ORDER)).limit(limit))
                return [_msg_view(m, p) for m, p in reversed(rows.all())]
            at = (
                await s.execute(
                    sa.select(Message.date).where(
                        Message.chat_id == chat_id, Message.message_id == anchor
                    )
                )
            ).scalar_one_or_none()
            if at is None:
                return []
            key = sa.tuple_(*_ORDER)
            point = sa.tuple_(sa.literal(at), sa.literal(anchor))
            n_before = {"before": limit, "after": 0, "around": limit // 2}[direction]
            n_after = {"before": 0, "after": limit, "around": limit - limit // 2 - 1}[direction]
            out: list[MessageView] = []
            if n_before:
                rows = await s.execute(
                    base.where(key < point).order_by(*(c.desc() for c in _ORDER)).limit(n_before)
                )
                out += [_msg_view(m, p) for m, p in reversed(rows.all())]
            if direction == "around":
                rows = await s.execute(base.where(Message.message_id == anchor))
                out += [_msg_view(m, p) for m, p in rows]
            if n_after:
                rows = await s.execute(base.where(key > point).order_by(*_ORDER).limit(n_after))
                out += [_msg_view(m, p) for m, p in rows]
            return out

    async def search(
        self,
        q: str,
        chat_id: int | None,
        since: datetime | None,
        until: datetime | None,
        offset: int,
        limit: int,
        person_id: int | None = None,
    ) -> tuple[list[SearchHit], int]:
        """Поиск по словам (русский и английский), новые первыми. `until` — не включая.
        `person_id` — его сообщения где угодно и весь личный чат с ним."""
        query = sa.func.websearch_to_tsquery(sa.literal_column("'russian'::regconfig"), q).op("||")(
            sa.func.websearch_to_tsquery(sa.literal_column("'english'::regconfig"), q)
        )
        where: list[sa.ColumnElement[bool]] = [Message.tsv.op("@@")(query)]
        if chat_id is not None:
            where.append(Message.chat_id == chat_id)
        if person_id is not None:
            where.append(sa.or_(Message.sender_id == person_id, Message.chat_id == person_id))
        if since is not None:
            where.append(Message.date >= since)
        if until is not None:
            where.append(Message.date < until)
        snippet = sa.func.ts_headline(
            sa.literal_column("'russian'::regconfig"), Message.text, query, _HEADLINE
        )
        stmt = (
            sa.select(Message, Person, Chat.title, snippet)
            .join(Chat, Chat.id == Message.chat_id)
            .outerjoin(Person, Person.id == Message.sender_id)
            .where(*where)
            .order_by(*(c.desc() for c in _ORDER))
            .offset(offset)
            .limit(limit)
        )
        async with self._sf() as s:
            hits = [
                SearchHit(
                    chat_id=m.chat_id,
                    chat_title=title,
                    message_id=m.message_id,
                    date=m.date,
                    sender_name=None if m.is_outgoing else _name(p),
                    outgoing=m.is_outgoing,
                    snippet=snip,
                )
                for m, p, title, snip in await s.execute(stmt)
            ]
            total = (
                await s.execute(sa.select(sa.func.count()).select_from(Message).where(*where))
            ).scalar_one()
        return hits, int(total)

    async def reports(self, offset: int, limit: int) -> tuple[list[ReportView], int]:
        """Архив дневных итогов и недельных сводок, новые первыми. Без текста — он только
        в `report`."""
        where = DailyReport.kind.in_(REPORT_KINDS)
        stmt = (
            sa.select(DailyReport)
            .where(where)
            .order_by(DailyReport.window_end.desc(), DailyReport.id.desc())
            .offset(offset)
            .limit(limit)
        )
        async with self._sf() as s:
            views = [_report(r, text="") for r in (await s.execute(stmt)).scalars()]
            total = (await s.execute(sa.select(sa.func.count()).where(where))).scalar_one()
        return views, int(total)

    async def report(self, report_id: int) -> ReportView | None:
        async with self._sf() as s:
            r = await s.get(DailyReport, report_id)
        return _report(r, r.text) if r is not None and r.kind in REPORT_KINDS else None

    def _people_stmt(
        self, now: datetime, with_ignored: bool = False
    ) -> sa.Select[Person, int, int, datetime | None, int, bool]:
        """Люди из личных чатов (не боты), с кем была переписка. «Игнорировать» — только
        с `with_ignored`: в списке их нет, но карточка открывается, чтобы снять метку."""
        msgs = _private_messages()
        stats = (
            sa.select(
                msgs.c.chat_id,
                sa.func.count().filter(msgs.c.date >= now - timedelta(days=30)).label("n30"),
                sa.func.max(msgs.c.date).label("last"),
            )
            .group_by(msgs.c.chat_id)
            .subquery()
        )
        # пункты с человеком — как в фильтре: из его личного чата и где он участник
        is_open = Item.status.in_(("open", "snoozed"))
        pairs = sa.union(
            sa.select(Item.id, Item.chat_id.label("pid")).where(is_open, Item.chat_id > 0),
            sa.select(Item.id, Item.person_id.label("pid")).where(
                is_open, Item.person_id.is_not(None)
            ),
        ).subquery()
        items = (
            sa.select(pairs.c.pid.label("chat_id"), sa.func.count().label("n"))
            .group_by(pairs.c.pid)
            .subquery()
        )
        return (
            sa.select(
                Person,
                Chat.id,
                sa.func.coalesce(stats.c.n30, 0).label("n30"),
                stats.c.last.label("last"),
                sa.func.coalesce(items.c.n, 0).label("open_items"),
                # как is_important этапа 5: метка или автоматически, но не «игнорировать»
                sa.and_(
                    sa.func.coalesce(Person.label, "") != "ignore",
                    sa.or_(
                        sa.func.coalesce(Person.label, "") == "important",
                        sa.func.coalesce(ContactStats.important_auto, False),
                    ),
                ).label("important"),
            )
            .join(Chat, Chat.id == Person.id)
            .join(stats, stats.c.chat_id == Chat.id)
            .outerjoin(items, items.c.chat_id == Chat.id)
            .outerjoin(ContactStats, ContactStats.chat_id == Chat.id)
            .where(
                Chat.kind == "private",
                Chat.is_bot.is_(False),
                Person.is_bot.is_(False),
                sa.true() if with_ignored else sa.func.coalesce(Person.label, "") != "ignore",
            )
        )

    async def people(
        self, query: str | None, now: datetime, offset: int, limit: int
    ) -> tuple[list[PersonView], int]:
        """Люди по числу сообщений за 30 дней, потом по последнему контакту."""
        stmt = self._people_stmt(now)
        query = (query or "").strip().lstrip("@")  # «@ivan» — это username
        if query:
            escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            name = sa.func.concat_ws(" ", Person.first_name, Person.last_name, Person.username)
            stmt = stmt.where(name.ilike(f"%{escaped}%", escape="\\"))
        page = (
            stmt.order_by(
                sa.literal_column("n30").desc(),
                sa.literal_column("last").desc().nulls_last(),
                Person.id,
            )
            .offset(offset)
            .limit(limit)
        )
        async with self._sf() as s:
            people = [_person(*row) for row in await s.execute(page)]
            total = (
                await s.execute(sa.select(sa.func.count()).select_from(stmt.subquery()))
            ).scalar_one()
        return people, int(total)

    async def person(self, person_id: int, now: datetime) -> PersonView | None:
        async with self._sf() as s:
            stmt = self._people_stmt(now, with_ignored=True).where(Person.id == person_id)
            row = (await s.execute(stmt)).first()
        return None if row is None else _person(*row)

    async def person_weeks(
        self, person_id: int, now: datetime, tz: ZoneInfo, weeks: int
    ) -> list[tuple[date, int, int]]:
        """Сообщения в личном чате по неделям (с понедельника по `tz`), старые первыми.

        Кортеж: начало недели, сколько написал он, сколько — владелец. Пустые недели — нули.
        """
        today = now.astimezone(tz).date()
        first = today - timedelta(days=today.weekday() + 7 * (weeks - 1))
        msgs = _private_messages(person_id, datetime.combine(first, time(), tz))
        week = sa.cast(
            sa.func.date_trunc("week", sa.func.timezone(str(tz), msgs.c.date)), sa.Date
        ).label("week")
        stmt = sa.select(
            week,
            sa.func.count().filter(msgs.c.is_outgoing.is_(False)),
            sa.func.count().filter(msgs.c.is_outgoing.is_(True)),
        ).group_by(week)
        async with self._sf() as s:
            counts = {w: (int(a), int(b)) for w, a, b in await s.execute(stmt)}
        out = []
        for k in range(weeks):
            w = first + timedelta(days=7 * k)
            theirs, mine = counts.get(w, (0, 0))
            out.append((w, theirs, mine))
        return out


def _private_messages(chat_id: int | None = None, since: datetime | None = None) -> sa.Subquery:
    """Сообщения личных чатов: `messages` ∪ `message_meta` (счётчики за 12 месяцев этапа 5).
    Одно сообщение из обеих таблиц — одна строка. Личный чат — id собеседника, положительный."""

    def part(t: type[Message] | type[MessageMeta]) -> sa.Select[int, int, datetime, bool]:
        stmt = sa.select(t.chat_id, t.message_id, t.date, t.is_outgoing).where(t.chat_id > 0)
        if chat_id is not None:
            stmt = stmt.where(t.chat_id == chat_id)
        if since is not None:
            stmt = stmt.where(t.date >= since)
        return stmt

    return sa.union(part(Message), part(MessageMeta)).subquery()


def _person(
    p: Person, chat_id: int, n30: int, last: datetime | None, open_items: int, important: bool
) -> PersonView:
    return PersonView(
        id=p.id,
        name=_name(p) or "Без имени",
        username=p.username,
        label=p.label,
        chat_id=chat_id,
        messages_30d=int(n30),
        last_contact=last,
        open_items=int(open_items),
        important=bool(important),
    )


def _report(r: DailyReport, text: str) -> ReportView:
    return ReportView(
        id=r.id,
        window_start=r.window_start,
        window_end=r.window_end,
        created_at=r.created_at,
        text=text,
        item_ids=[int(i) for i in r.item_ids],
        kind=r.kind,
    )
