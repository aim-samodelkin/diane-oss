"""ProcessingRepo: эпизоды, пункты и учёт вызовов модели. Тексты сообщений в логи не пишем."""

from datetime import datetime, timedelta
from decimal import Decimal

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import distinct_on, insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import InstrumentedAttribute, aliased

from diane.processing.rules import confirms_delivery, confirms_time_answer
from diane.processing.types import (
    AnalysisRecord,
    CtxMessage,
    EpisodeContext,
    EpisodeTail,
    LLMCallRecord,
    MsgRef,
    NewItem,
    OpenItem,
    Segment,
)
from diane.storage.items import hint_counts
from diane.storage.models import Alert, Chat, Episode, Feedback, Item, LLMCall, Message, Person


def _sender_name(
    sender_id: int | None, first: str | None, last: str | None, username: str | None
) -> str:
    if sender_id is None:
        return "?"
    full = " ".join(p for p in (first, last) if p)
    if full:
        return full
    if username:
        return f"@{username}"
    return str(sender_id)


async def _close_confirmed(
    s: AsyncSession, chat_id: int, episode_id: int, hints: list[int]
) -> None:
    """Последняя реплика в личном чате прямо отвечает на единственный исходный пункт."""
    source = aliased(Message)
    later = aliased(Message)
    sibling = aliased(Item)
    stmt = (
        sa.select(Item, source, Message)
        .select_from(Item)
        .join(Chat, Chat.id == Item.chat_id)
        .join(
            source,
            sa.and_(source.chat_id == Item.chat_id, source.message_id == Item.source_message_id),
        )
        .join(
            Message, sa.and_(Message.chat_id == Item.chat_id, Message.reply_to == source.message_id)
        )
        .where(
            Item.chat_id == chat_id,
            Chat.kind == "private",
            Chat.mode != "off",
            Item.id.in_(hints),
            Item.status == "open",
            Item.source == "analysis",
            Item.remind_at.is_(None),
            Item.snoozed_until.is_(None),
            Item.last_seen_episode_id.is_(None),
            Item.type.in_(("promise_mine", "promise_theirs", "request_to_me", "question_to_me")),
            source.episode_id == Item.episode_id,
            Message.episode_id == episode_id,
            source.episode_id != episode_id,
            Message.date > source.date,
            ~source.deleted,
            ~Message.deleted,
            ~source.edited,
            ~Message.edited,
            ~sa.exists().where(Feedback.target_type == "item", Feedback.target_id == Item.id),
            ~sa.exists().where(
                sibling.chat_id == Item.chat_id,
                sibling.source_message_id == Item.source_message_id,
                sibling.id != Item.id,
            ),
            ~sa.exists().where(
                later.chat_id == Message.chat_id,
                later.message_id != Message.message_id,
                later.date >= Message.date,
            ),
        )
        .with_for_update(of=Item)
    )
    for item, original, reply in await s.execute(stmt):
        if original.is_outgoing != (item.type == "promise_mine") or reply.is_outgoing != (
            item.type != "promise_theirs"
        ):
            continue
        confirmed = (
            confirms_time_answer(original.text or "", reply.text or "")
            if item.type == "question_to_me"
            else confirms_delivery(item.text, original.text or "", reply.text or "")
        )
        if confirmed:
            item.status = "done"
            item.closed_by = "auto"
            item.closed_at = sa.func.now()


# Решения и обещания других людей остаются доступными для поиска.
_REFERENCE = ("decision", "promise_theirs")


def _repeat(episode_id: int, end_at: datetime, item: NewItem | None = None) -> dict[str, object]:
    # Оба варианта повтора (same_as и точный ключ) возвращают ту же карточку.
    wake = sa.and_(
        Item.status == "archived",
        Item.type.not_in(_REFERENCE)
        if not item or not item.due_date
        else Item.type != "promise_theirs",
        Item.source == "analysis",
        Item.updated_at < end_at,
    )
    changes: dict[str, object] = {}
    if item and item.due_date:
        changes["due_date"] = sa.case((wake, item.due_date), else_=Item.due_date)
        changes["due_text"] = sa.case((wake, item.due_text), else_=Item.due_text)
    return {
        **changes,
        "last_seen_episode_id": episode_id,
        "updated_at": sa.func.now(),
        "status": sa.case((wake, "open"), else_=Item.status),
        "suggested_done_episode_id": sa.case(
            (wake, sa.null()), else_=Item.suggested_done_episode_id
        ),
    }


class ProcessingRepo:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def chats_with_unassigned(self) -> list[int]:
        """Чаты не в `off`, где есть сообщения без эпизода (удалённые не считаем)."""
        stmt = (
            sa.select(Message.chat_id)
            .join(Chat, Chat.id == Message.chat_id)
            .where(Chat.mode != "off", Message.episode_id.is_(None), Message.deleted.is_(False))
            .group_by(Message.chat_id)
            .order_by(Message.chat_id)
        )
        async with self._sf() as s:
            return [int(c) for c in (await s.execute(stmt)).scalars()]

    async def episode_tail(self, chat_id: int) -> EpisodeTail | None:
        """Последний эпизод чата по `end_at` вместе с id его сообщений."""
        async with self._sf() as s:
            ep = (
                await s.execute(
                    sa.select(Episode)
                    .where(Episode.chat_id == chat_id)
                    .order_by(Episode.end_at.desc(), Episode.id.desc())
                    .limit(1)
                )
            ).scalar()
            if ep is None:
                return None
            ids = (
                await s.execute(
                    sa.select(Message.message_id).where(
                        Message.chat_id == chat_id, Message.episode_id == ep.id
                    )
                )
            ).scalars()
            return EpisodeTail(
                episode_id=ep.id,
                status=ep.status,
                start_at=ep.start_at,
                end_at=ep.end_at,
                message_count=ep.message_count,
                char_count=ep.char_count,
                message_ids=frozenset(int(i) for i in ids),
            )

    async def unassigned_messages(self, chat_id: int) -> list[MsgRef]:
        stmt = (
            sa.select(
                Message.message_id,
                Message.date,
                Message.reply_to,
                sa.func.length(Message.text).label("chars"),
            )
            .where(
                Message.chat_id == chat_id,
                Message.episode_id.is_(None),
                Message.deleted.is_(False),
            )
            .order_by(Message.date, Message.message_id)
        )
        async with self._sf() as s:
            return [
                MsgRef(r.message_id, r.date, r.reply_to, int(r.chars))
                for r in await s.execute(stmt)
            ]

    async def apply_segments(
        self, chat_id: int, segments: list[Segment], now: datetime, gap: timedelta
    ) -> tuple[int, int]:
        """Создаёт эпизоды или дописывает в существующие. Возвращает (создано, дописано).

        Все сегменты, кроме последнего, закрыты. Последний открыт, если он свежее `gap`.
        """
        segs = [g for g in segments if g.messages]
        created = appended = 0
        prev_ep_id: int | None = None
        async with self._sf() as s, s.begin():
            for n, seg in enumerate(segs):
                is_last = n == len(segs) - 1
                ids = [m.message_id for m in seg.messages]
                is_new = seg.episode_id is None
                if seg.episode_id is None:
                    parent_id = prev_ep_id if seg.parent_is_previous else seg.parent_id
                    ep_id = (
                        await s.execute(
                            sa.insert(Episode)
                            .values(
                                chat_id=chat_id,
                                status="closed",
                                start_at=seg.messages[0].date,
                                end_at=seg.messages[-1].date,
                                first_message_id=ids[0],
                                last_message_id=ids[-1],
                                message_count=0,
                                char_count=0,
                                parent_id=parent_id,
                            )
                            .returning(Episode.id)
                        )
                    ).scalar_one()
                else:
                    ep_id = seg.episode_id
                await s.execute(
                    sa.update(Message)
                    .where(Message.chat_id == chat_id, Message.message_id.in_(ids))
                    .values(episode_id=ep_id)
                )
                agg = (
                    await s.execute(
                        sa.select(
                            sa.func.min(Message.date),
                            sa.func.max(Message.date),
                            sa.func.min(Message.message_id),
                            sa.func.max(Message.message_id),
                            sa.func.count(),
                            sa.func.coalesce(sa.func.sum(sa.func.length(Message.text)), 0),
                        ).where(
                            Message.chat_id == chat_id,
                            Message.episode_id == ep_id,
                            Message.deleted.is_(False),
                        )
                    )
                ).one()
                start_at, end_at, first_id, last_id, count, chars = agg
                if not count:
                    # все сообщения сегмента удалили между чтением и записью
                    if is_new:
                        await s.execute(sa.delete(Episode).where(Episode.id == ep_id))
                    continue
                prev_ep_id = ep_id
                if is_new:
                    created += 1
                else:
                    appended += 1
                values: dict[str, object] = {
                    "start_at": start_at,
                    "end_at": end_at,
                    "first_message_id": first_id,
                    "last_message_id": last_id,
                    "message_count": count,
                    "char_count": int(chars),
                    "updated_at": sa.func.now(),
                }
                keep_open = is_last and now - end_at <= gap
                new_status = "open" if keep_open else "closed"
                # разобранные и пропущенные эпизоды статус не меняют
                values["status"] = sa.case(
                    (Episode.status.in_(["open", "closed"]), new_status), else_=Episode.status
                )
                await s.execute(sa.update(Episode).where(Episode.id == ep_id).values(**values))
        return created, appended

    async def close_stale(self, before: datetime) -> int:
        stmt = (
            sa.update(Episode)
            .where(Episode.status == "open", Episode.end_at < before)
            .values(status="closed", updated_at=sa.func.now())
        )
        async with self._sf() as s, s.begin():
            return int((await s.execute(stmt)).rowcount)  # type: ignore[attr-defined]

    @staticmethod
    def _queue_filter(max_attempts: int, ep: type[Episode] = Episode) -> sa.ColumnElement[bool]:
        """Эпизод ждёт разбора: `closed` или `failed` с попытками в запасе."""
        return sa.or_(
            ep.status == "closed",
            sa.and_(ep.status == "failed", ep.attempts < max_attempts),
        )

    async def analysis_queue(
        self, limit: int, max_attempts: int, items_since: datetime
    ) -> list[int]:
        """Id эпизодов к разбору, не больше одного на чат.

        Первый ярус — эпизоды с `end_at >= items_since` (из них создаются пункты) и все их
        предки по `parent_id`, которые ещё в очереди: родитель разбирается раньше
        продолжения, и его краткое содержание попадает в контекст. В каждом чате берём
        самый старый кандидат, по возрастанию `end_at` — так обещание разбирается раньше
        эпизода, где его выполнили. Если самый старый кандидат ждёт родителя, чат в этой
        пачке пропускаем: поздние эпизоды чата его не обгоняют.

        Только когда первый ярус пуст — история старше `items_since`: в каждом чате самый
        новый, от новых к старым. Один чат в пачке — один эпизод: нет гонки параллельных
        вставок пунктов.
        """
        up = aliased(Episode)
        candidates = (
            sa.select(Episode.id, Episode.parent_id)
            .where(self._queue_filter(max_attempts), Episode.end_at >= items_since)
            .cte("candidates", recursive=True)
        )
        candidates = candidates.union(
            sa.select(up.id, up.parent_id)
            .join(candidates, up.id == candidates.c.parent_id)
            .where(self._queue_filter(max_attempts, up))
        )
        oldest = (
            sa.select(Episode.id, Episode.end_at, Episode.parent_id)
            .join(candidates, candidates.c.id == Episode.id)
            .ext(distinct_on(Episode.chat_id))
            .order_by(Episode.chat_id, Episode.end_at, Episode.id)
            .subquery()
        )
        # родитель ещё ждёт разбора: открыт или в очереди (исчерпанный failed не ждёт)
        parent = aliased(Episode)
        parent_pending = sa.or_(
            parent.status == "open",
            self._queue_filter(max_attempts, parent),
        )
        recent = (
            sa.select(oldest.c.id, oldest.c.end_at)
            .outerjoin(parent, parent.id == oldest.c.parent_id)
            .where(sa.or_(parent.id.is_(None), sa.not_(parent_pending)))
            .subquery()
        )
        old = (
            sa.select(Episode.id, Episode.end_at)
            .where(self._queue_filter(max_attempts), Episode.end_at < items_since)
            .ext(distinct_on(Episode.chat_id))
            .order_by(Episode.chat_id, Episode.end_at.desc(), Episode.id.desc())
            .subquery()
        )
        async with self._sf() as s:
            ids = (
                await s.execute(
                    sa.select(recent.c.id).order_by(recent.c.end_at, recent.c.id).limit(limit)
                )
            ).scalars()
            result = [int(i) for i in ids]
            if result:
                return result
            ids = (
                await s.execute(
                    sa.select(old.c.id).order_by(old.c.end_at.desc(), old.c.id.desc()).limit(limit)
                )
            ).scalars()
            return [int(i) for i in ids]

    async def queue_totals(self, max_attempts: int) -> tuple[int, int]:
        """Сколько эпизодов в очереди и сколько в них символов."""
        stmt = sa.select(
            sa.func.count(), sa.func.coalesce(sa.func.sum(Episode.char_count), 0)
        ).where(self._queue_filter(max_attempts))
        async with self._sf() as s:
            count, chars = (await s.execute(stmt)).one()
        return int(count), int(chars)

    async def open_items(self, limit: int) -> list[OpenItem]:
        """Открытые пункты с текстами для владельца, новые первыми."""
        stmt = (
            sa.select(Item)
            .where(Item.status == "open")
            .order_by(Item.created_at.desc(), Item.id.desc())
            .limit(limit)
        )
        async with self._sf() as s:
            return [
                OpenItem(i.id, i.type, i.text, i.person_id, i.due_date)
                for i in (await s.execute(stmt)).scalars()
            ]

    async def load_episode(self, episode_id: int) -> EpisodeContext:
        async with self._sf() as s:
            row = (
                await s.execute(
                    sa.select(
                        Episode,
                        Chat.kind,
                        Chat.title,
                        Chat.participants,
                        Chat.mode,
                        Chat.is_client,
                        Person.label,
                    )
                    .join(Chat, Chat.id == Episode.chat_id)
                    .outerjoin(Person, sa.and_(Person.id == Chat.id, Chat.kind == "private"))
                    .where(Episode.id == episode_id)
                )
            ).one()
            ep: Episode = row[0]
            msgs = await s.execute(
                sa.select(
                    Message.message_id,
                    Message.date,
                    Message.sender_id,
                    Message.is_outgoing,
                    Message.reply_to,
                    Message.text,
                    Message.media_type,
                    Person.first_name,
                    Person.last_name,
                    Person.username,
                )
                .outerjoin(Person, Person.id == Message.sender_id)
                .where(
                    Message.chat_id == ep.chat_id,
                    Message.episode_id == episode_id,
                    Message.deleted.is_(False),
                )
                .order_by(Message.date, Message.message_id)
            )
            messages = [
                CtxMessage(
                    message_id=m.message_id,
                    date=m.date,
                    sender_id=m.sender_id,
                    sender_name=_sender_name(m.sender_id, m.first_name, m.last_name, m.username),
                    is_outgoing=m.is_outgoing,
                    reply_to=m.reply_to,
                    text=m.text,
                    media_type=m.media_type,
                )
                for m in msgs
            ]
            parent_summary = None
            if ep.parent_id is not None:
                parent_summary = (
                    await s.execute(sa.select(Episode.summary).where(Episode.id == ep.parent_id))
                ).scalar()
            # пункты из эпизодов позже этого не показываем: «выполнено» — только про прошлое
            source = aliased(Episode)
            items = await s.execute(
                sa.select(Item.id, Item.type, Item.text, Item.person_id, Item.due_date)
                .join(source, source.id == Item.episode_id)
                .where(
                    Item.chat_id == ep.chat_id,
                    sa.or_(
                        Item.status.in_(["open", "snoozed"]),
                        sa.and_(
                            Item.status == "archived",
                            Item.source == "analysis",
                            Item.updated_at < ep.end_at,
                            Item.type.not_in(_REFERENCE),
                        ),
                    ),
                    source.end_at <= ep.end_at,
                )
                .order_by(Item.id)
            )
            open_items = [OpenItem(i.id, i.type, i.text, i.person_id, i.due_date) for i in items]
        return EpisodeContext(
            episode_id=ep.id,
            chat_id=ep.chat_id,
            chat_kind=row.kind,
            chat_title=row.title,
            participants=row.participants,
            mode=row.mode,
            person_label=row.label,
            start_at=ep.start_at,
            end_at=ep.end_at,
            messages=messages,
            parent_summary=parent_summary,
            open_items=open_items,
            message_count=ep.message_count,
            is_client=row.is_client,
        )

    async def save_analysis(
        self,
        episode_id: int,
        rec: AnalysisRecord,
        new_items: list[NewItem],
        seen_ids: list[int],
        done_hint_ids: list[int],
        message_count: int,
        *,
        auto_close: bool = False,
    ) -> tuple[int, int] | None:
        """Сохраняет разбор в одной транзакции. Возвращает (новых пунктов, повторов).

        `message_count` — сколько сообщений было в эпизоде при загрузке. Если склейка
        дописала в эпизод сообщение или эпизод уже не ждёт разбора (разобран, пропущен),
        ничего не пишем и возвращаем None: эпизод останется в очереди как был.
        """
        new = repeats = 0
        async with self._sf() as s, s.begin():
            episode = (
                await s.execute(
                    sa.update(Episode)
                    .where(
                        Episode.id == episode_id,
                        Episode.message_count == message_count,
                        Episode.status.in_(["closed", "failed"]),
                    )
                    .values(
                        status="analyzed",
                        summary=rec.summary,
                        topics=rec.topics,
                        entities=rec.entities,
                        importance=rec.importance,
                        importance_model=rec.importance_model,
                        importance_reason=rec.importance_reason,
                        model=rec.model,
                        prompt_version=rec.prompt_version,
                        cost_usd=rec.cost_usd,
                        analyzed_at=sa.func.now(),
                        updated_at=sa.func.now(),
                    )
                    .returning(Episode.chat_id, Episode.end_at)
                )
            ).one_or_none()
            if episode is None:
                return None
            chat_id, end_at = episode
            for it in new_items:
                reference = it.type == "promise_theirs" or (
                    it.type == "decision" and it.due_date is None
                )
                ins = insert(Item).values(
                    type=it.type,
                    status="archived" if reference else "open",
                    text=it.text,
                    chat_id=chat_id,
                    episode_id=episode_id,
                    source_message_id=it.source_message_id,
                    person_id=it.person_id,
                    due_date=it.due_date,
                    due_text=it.due_text,
                    dedup_key=it.dedup_key,
                )
                # xmax = 0 — строка вставлена, а не обновлена по конфликту
                stmt: sa.Executable = ins.on_conflict_do_update(
                    index_elements=[Item.chat_id, Item.type, Item.dedup_key],
                    index_where=sa.text(
                        "status IN ('open', 'snoozed') OR (status='archived' AND source='analysis')"
                    ),
                    set_=_repeat(episode_id, end_at, it),
                    where=sa.or_(Item.status != "archived", Item.updated_at < end_at),
                ).returning(sa.literal_column("(xmax = 0)").label("inserted"))
                if (await s.execute(stmt)).scalar_one_or_none():
                    new += 1
                else:
                    repeats += 1
            if seen_ids:
                await s.execute(
                    sa.update(Item)
                    .where(
                        Item.id.in_(seen_ids),
                        sa.or_(Item.status != "archived", Item.updated_at < end_at),
                        Item.chat_id == chat_id,
                        Item.status.in_(("open", "snoozed", "archived")),
                    )
                    .values(**_repeat(episode_id, end_at))
                )
            done_hint_ids = [i for i in done_hint_ids if i not in seen_ids]
            if done_hint_ids:
                await s.execute(
                    sa.update(Item)
                    .where(
                        Item.id.in_(done_hint_ids),
                        Item.chat_id == chat_id,
                        Item.status.in_(["open", "snoozed"]),
                    )
                    .values(suggested_done_episode_id=episode_id, updated_at=sa.func.now())
                )
                if auto_close and not new_items and not seen_ids:
                    await _close_confirmed(s, chat_id, episode_id, done_hint_ids)
        return new, repeats

    async def mark_episode(
        self,
        episode_id: int,
        status: str,
        skip_reason: str | None = None,
        attempt: bool = False,
    ) -> None:
        values: dict[str, object] = {
            "status": status,
            "skip_reason": skip_reason,
            "updated_at": sa.func.now(),
        }
        if attempt:
            values["attempts"] = Episode.attempts + 1
        async with self._sf() as s, s.begin():
            await s.execute(sa.update(Episode).where(Episode.id == episode_id).values(**values))

    async def record_llm_call(self, rec: LLMCallRecord) -> None:
        async with self._sf() as s, s.begin():
            await s.execute(
                sa.insert(LLMCall).values(
                    task=rec.task,
                    model=rec.model,
                    episode_id=rec.episode_id,
                    prompt_tokens=rec.prompt_tokens,
                    completion_tokens=rec.completion_tokens,
                    cost_usd=rec.cost_usd,
                    duration_ms=rec.duration_ms,
                    ok=rec.ok,
                    error=rec.error,
                )
            )

    async def spent_since(self, t: datetime) -> Decimal:
        stmt = sa.select(sa.func.coalesce(sa.func.sum(LLMCall.cost_usd), 0)).where(
            LLMCall.created_at >= t
        )
        async with self._sf() as s:
            return Decimal((await s.execute(stmt)).scalar_one())

    async def stats(self) -> dict[str, dict[str, int]]:
        """Эпизоды по статусам, пункты по типам и по статусам, подсказки «сделано»,
        сигналы по статусам (за всё время)."""
        async with self._sf() as s:

            async def _count(col: InstrumentedAttribute[str]) -> dict[str, int]:
                rows = await s.execute(sa.select(col, sa.func.count()).group_by(col))
                return {str(k): int(v) for k, v in rows}

            return {
                "episodes": await _count(Episode.status),
                "items_by_type": await _count(Item.type),
                "items_by_status": await _count(Item.status),
                "done_hints": await hint_counts(s),
                "alerts": await _count(Alert.status),
            }
