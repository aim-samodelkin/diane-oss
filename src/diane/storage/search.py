"""SearchRepo: очередь векторизации эпизодов и длинных сообщений, запись векторов,
поиск по словам (FTS) и по смыслу (косинус в pgvector).

Тексты отсюда уходят только в модель эмбеддингов и в результаты поиска для владельца и
агента, не в логи. Поиск не находит удалённые сообщения и выключенные чаты.
"""

import hashlib
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from diane.reader.types import ChatMode
from diane.search.hybrid import HIT_TEXT_CHARS, Hit, SearchFilter, clip
from diane.search.links import message_link
from diane.storage.models import Chat, Episode, EpisodeEmbedding, Message, MessageEmbedding

# Текст эпизода без краткого содержания — из стольких первых сообщений.
_FALLBACK_MESSAGES = 10


@dataclass(frozen=True)
class EpisodeDoc:
    id: int
    chat_title: str
    summary: str | None
    topics: list[str]
    texts: list[str]
    message_count: int


@dataclass(frozen=True)
class MessageDoc:
    chat_id: int
    message_id: int
    text: str


def text_hash(text: str) -> str:
    """md5 текста — как `md5(text)` в Postgres (UTF-8)."""
    return hashlib.md5(text.encode(), usedforsecurity=False).hexdigest()


def _episode_pending(model: str) -> sa.ColumnElement[bool]:
    """Эпизод не открыт и вектора нет или он устарел."""
    ee = EpisodeEmbedding
    return sa.and_(
        Episode.status != "open",
        sa.or_(
            ee.episode_id.is_(None),
            ee.model != model,
            sa.and_(ee.with_summary.is_(False), Episode.summary.is_not(None)),
            ee.message_count != Episode.message_count,
        ),
    )


def _message_long(min_chars: int) -> sa.ColumnElement[bool]:
    return sa.and_(sa.func.length(Message.text) >= min_chars, Message.deleted.is_(False))


def _message_pending(model: str, min_chars: int) -> sa.ColumnElement[bool]:
    """Длинное неудалённое сообщение без вектора, с вектором другой модели или после правки."""
    me = MessageEmbedding
    return sa.and_(
        _message_long(min_chars),
        sa.or_(
            me.message_id.is_(None),
            me.model != model,
            me.text_hash != sa.func.md5(Message.text),
        ),
    )


def _episode_join() -> Any:
    return sa.outerjoin(Episode, EpisodeEmbedding, EpisodeEmbedding.episode_id == Episode.id)


def _message_join() -> Any:
    return sa.outerjoin(
        Message,
        MessageEmbedding,
        sa.and_(
            MessageEmbedding.chat_id == Message.chat_id,
            MessageEmbedding.message_id == Message.message_id,
        ),
    )


def message_filter(f: SearchFilter) -> list[sa.ColumnElement[bool]]:
    """Условия на `Message` (+ `Chat` в запросе): живое сообщение, чат не выключен,
    фильтр поиска."""
    conds: list[sa.ColumnElement[bool]] = [
        Message.deleted.is_(False),
        Chat.mode != ChatMode.OFF.value,
    ]
    if f.person_id is not None:
        conds.append(sa.or_(Message.chat_id == f.person_id, Message.sender_id == f.person_id))
    if f.chat_id is not None:
        conds.append(Message.chat_id == f.chat_id)
    if f.since is not None:
        conds.append(Message.date >= f.since)
    if f.until is not None:
        conds.append(Message.date < f.until)
    return conds


def _alive_in_episode(*where: sa.ColumnElement[bool]) -> sa.Exists:
    m = aliased(Message)
    return sa.exists().where(m.episode_id == Episode.id, m.deleted.is_(False), *where)


def episode_filter(f: SearchFilter) -> list[sa.ColumnElement[bool]]:
    """Условия на `Episode` (+ `Chat`): есть живое сообщение, чат не выключен, фильтр.

    Человек — личный чат с ним или эпизод, где есть его сообщение. Даты — эпизод
    пересекает окно [since, until).
    """
    conds: list[sa.ColumnElement[bool]] = [
        Chat.mode != ChatMode.OFF.value,
        _alive_in_episode(),
    ]
    if f.person_id is not None:
        m = aliased(Message)
        conds.append(
            sa.or_(
                Episode.chat_id == f.person_id,
                sa.exists().where(
                    m.episode_id == Episode.id,
                    m.sender_id == f.person_id,
                    m.deleted.is_(False),
                ),
            )
        )
    if f.chat_id is not None:
        conds.append(Episode.chat_id == f.chat_id)
    if f.since is not None:
        conds.append(Episode.end_at >= f.since)
    if f.until is not None:
        conds.append(Episode.start_at < f.until)
    return conds


def episode_columns() -> tuple[Any, ...]:
    """Колонки эпизода для `episode_hits`; запрос должен соединить `Chat`."""
    m = aliased(Message)
    first_alive = (
        sa.select(sa.func.min(m.message_id))
        .where(m.episode_id == Episode.id, m.deleted.is_(False))
        .correlate(Episode)
        .scalar_subquery()
    )
    return (
        Episode.id,
        Episode.chat_id,
        Chat.title,
        Chat.kind,
        Episode.start_at,
        Episode.summary,
        first_alive.label("first_id"),
    )


async def _first_texts(s: AsyncSession, episode_ids: list[int]) -> dict[int, str]:
    """Начало живых сообщений эпизодов: до 300 символов, строки через перевод строки."""
    if not episode_ids:
        return {}
    n = (
        sa.func.row_number()
        .over(partition_by=Message.episode_id, order_by=(Message.date, Message.message_id))
        .label("n")
    )
    sub = (
        sa.select(Message.episode_id, Message.text, n)
        .where(
            Message.episode_id.in_(episode_ids),
            Message.deleted.is_(False),
            Message.text != "",
        )
        .subquery()
    )
    rows = await s.execute(
        sa.select(sub.c.episode_id, sub.c.text)
        .where(sub.c.n <= _FALLBACK_MESSAGES)
        .order_by(sub.c.episode_id, sub.c.n)
    )
    parts: dict[int, list[str]] = {}
    for episode_id, text in rows:
        acc = parts.setdefault(int(episode_id), [])
        if sum(len(t) + 1 for t in acc) <= HIT_TEXT_CHARS:
            acc.append(text.strip())
    return {e: clip("\n".join(p)) for e, p in parts.items()}


async def episode_hits(s: AsyncSession, rows: Sequence[Any], scores: Sequence[float]) -> list[Hit]:
    """Строки `episode_columns()` → попадания. Нет краткого содержания — начало сообщений."""
    texts = await _first_texts(s, [r.id for r in rows if not r.summary])
    return [
        Hit(
            episode_id=r.id,
            chat_id=r.chat_id,
            chat_title=r.title,
            chat_kind=r.kind,
            message_id=r.first_id,
            at=r.start_at,
            text=clip(r.summary) if r.summary else texts.get(r.id, ""),
            score=score,
            link=None if r.first_id is None else message_link(r.chat_id, r.kind, r.first_id),
        )
        for r, score in zip(rows, scores, strict=True)
    ]


def _message_hit(r: Any, score: float) -> Hit:
    return Hit(
        episode_id=r.episode_id,
        chat_id=r.chat_id,
        chat_title=r.title,
        chat_kind=r.kind,
        message_id=r.message_id,
        at=r.date,
        text=clip(r.text),
        score=score,
        link=message_link(r.chat_id, r.kind, r.message_id),
    )


def _message_columns() -> tuple[Any, ...]:
    return (
        Message.chat_id,
        Message.message_id,
        Message.episode_id,
        Message.date,
        Message.text,
        Chat.title,
        Chat.kind,
    )


def _narrowed(f: SearchFilter) -> bool:
    return any(v is not None for v in (f.person_id, f.chat_id, f.since, f.until))


class SearchRepo:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def pending_episodes(
        self, model: str, limit: int, exclude: Collection[int] = ()
    ) -> list[EpisodeDoc]:
        """Эпизоды без свежего вектора, сначала новые, с текстами неудалённых сообщений.

        `exclude` — битые эпизоды, которые этот процесс уже пропустил.
        """
        stmt = (
            sa.select(
                Episode.id,
                Chat.title,
                Episode.summary,
                Episode.topics,
                Episode.message_count,
            )
            .select_from(_episode_join())
            .join(Chat, Chat.id == Episode.chat_id)
            .where(_episode_pending(model))
            .where(Episode.id.not_in(list(exclude)) if exclude else sa.true())
            .order_by(Episode.end_at.desc(), Episode.id.desc())
            .limit(limit)
        )
        async with self._sf() as s:
            rows = (await s.execute(stmt)).all()
            if not rows:
                return []
            texts: dict[int, list[str]] = {r.id: [] for r in rows}
            msgs = await s.execute(
                sa.select(Message.episode_id, Message.text)
                .where(
                    Message.episode_id.in_(list(texts)),
                    Message.deleted.is_(False),
                    Message.text != "",
                )
                .order_by(Message.episode_id, Message.date, Message.message_id)
            )
            for episode_id, text in msgs:
                if episode_id is not None:
                    texts[episode_id].append(text)
        return [
            EpisodeDoc(
                id=r.id,
                chat_title=r.title,
                summary=r.summary,
                topics=[str(t) for t in r.topics],
                texts=texts[r.id],
                message_count=r.message_count,
            )
            for r in rows
        ]

    async def pending_messages(
        self, model: str, min_chars: int, limit: int, exclude: Collection[tuple[int, int]] = ()
    ) -> list[MessageDoc]:
        """Длинные сообщения без свежего вектора, сначала новые. `exclude` — битые
        (chat_id, message_id), которые этот процесс уже пропустил."""
        stmt = (
            sa.select(Message.chat_id, Message.message_id, Message.text)
            .select_from(_message_join())
            .where(_message_pending(model, min_chars))
            .where(
                sa.tuple_(Message.chat_id, Message.message_id).not_in(list(exclude))
                if exclude
                else sa.true()
            )
            .order_by(Message.date.desc(), Message.chat_id, Message.message_id.desc())
            .limit(limit)
        )
        async with self._sf() as s:
            rows = (await s.execute(stmt)).all()
        return [MessageDoc(r.chat_id, r.message_id, r.text) for r in rows]

    async def save_episode_vectors(
        self, model: str, rows: list[tuple[EpisodeDoc, list[float]]]
    ) -> None:
        if not rows:
            return
        values = [
            {
                "episode_id": d.id,
                "model": model,
                "with_summary": d.summary is not None,
                "message_count": d.message_count,
                "embedding": v,
            }
            for d, v in rows
        ]
        stmt = insert(EpisodeEmbedding).values(values)
        stmt = stmt.on_conflict_do_update(
            index_elements=[EpisodeEmbedding.episode_id],
            set_={
                "model": stmt.excluded.model,
                "with_summary": stmt.excluded.with_summary,
                "message_count": stmt.excluded.message_count,
                "embedding": stmt.excluded.embedding,
                "created_at": sa.func.now(),
            },
        )
        async with self._sf() as s, s.begin():
            await s.execute(stmt)

    async def save_message_vectors(
        self, model: str, rows: list[tuple[MessageDoc, list[float]]]
    ) -> None:
        if not rows:
            return
        values = [
            {
                "chat_id": d.chat_id,
                "message_id": d.message_id,
                "model": model,
                # хеш того текста, что векторизовали: правка после чтения — снова в очередь
                "text_hash": text_hash(d.text),
                "embedding": v,
            }
            for d, v in rows
        ]
        stmt = insert(MessageEmbedding).values(values)
        stmt = stmt.on_conflict_do_update(
            index_elements=[MessageEmbedding.chat_id, MessageEmbedding.message_id],
            set_={
                "model": stmt.excluded.model,
                "text_hash": stmt.excluded.text_hash,
                "embedding": stmt.excluded.embedding,
                "created_at": sa.func.now(),
            },
        )
        async with self._sf() as s, s.begin():
            await s.execute(stmt)

    async def embed_counts(self, model: str, min_chars: int) -> dict[str, int]:
        """Сколько эпизодов и длинных сообщений с вектором и в очереди. Только числа."""
        pending_ep = sa.func.count().filter(_episode_pending(model))
        pending_msg = sa.func.count().filter(_message_pending(model, min_chars))
        async with self._sf() as s:
            ep_total, ep_pending = (
                await s.execute(
                    sa.select(sa.func.count(), pending_ep)
                    .select_from(_episode_join())
                    .where(Episode.status != "open")
                )
            ).one()
            msg_total, msg_pending = (
                await s.execute(
                    sa.select(sa.func.count(), pending_msg)
                    .select_from(_message_join())
                    .where(_message_long(min_chars))
                )
            ).one()
        return {
            "episodes_done": int(ep_total - ep_pending),
            "episodes_pending": int(ep_pending),
            "messages_done": int(msg_total - msg_pending),
            "messages_pending": int(msg_pending),
        }

    async def keyword(self, query: str, f: SearchFilter, limit: int) -> list[Hit]:
        """Сообщения по словам: `websearch_to_tsquery` russian ИЛИ english, порядок —
        `ts_rank`, при равенстве новые первыми."""
        if not query.strip():
            return []
        tsq = sa.func.websearch_to_tsquery("russian", query).op("||")(
            sa.func.websearch_to_tsquery("english", query)
        )
        rank = sa.func.ts_rank(Message.tsv, tsq, type_=sa.Float).label("rank")
        stmt = (
            sa.select(*_message_columns(), rank)
            .join(Chat, Chat.id == Message.chat_id)
            .where(Message.tsv.op("@@")(tsq), *message_filter(f))
            .order_by(rank.desc(), Message.date.desc(), Message.message_id.desc())
            .limit(limit)
        )
        async with self._sf() as s:
            rows = (await s.execute(stmt)).all()
        return [_message_hit(r, float(r.rank)) for r in rows]

    async def semantic(
        self, vector: list[float], f: SearchFilter, limit: int, model: str | None = None
    ) -> list[Hit]:
        """Эпизоды и длинные сообщения по косинусу к `vector`, ближние первыми.
        `score` = 1 − косинусное расстояние. `model` — только векторы этой модели."""
        ee, me = EpisodeEmbedding, MessageEmbedding
        d_ep = ee.embedding.cosine_distance(vector).label("d")
        ep_stmt = (
            sa.select(*episode_columns(), d_ep)
            .select_from(ee)
            .join(Episode, Episode.id == ee.episode_id)
            .join(Chat, Chat.id == Episode.chat_id)
            .where(*episode_filter(f), ee.model == model if model else sa.true())
            .order_by(d_ep)
            .limit(limit)
        )
        d_msg = me.embedding.cosine_distance(vector).label("d")
        msg_stmt = (
            sa.select(*_message_columns(), d_msg)
            .select_from(me)
            .join(
                Message,
                sa.and_(Message.chat_id == me.chat_id, Message.message_id == me.message_id),
            )
            .join(Chat, Chat.id == Message.chat_id)
            .where(*message_filter(f), me.model == model if model else sa.true())
            .order_by(d_msg)
            .limit(limit)
        )
        async with self._sf() as s, s.begin():
            if _narrowed(f):
                # HNSW отбирает ближних до фильтра и с узким фильтром теряет попадания.
                # Векторов мало (тысячи) — точный перебор быстрый.
                await s.execute(sa.text("SET LOCAL enable_indexscan = off"))
            ep_rows = (await s.execute(ep_stmt)).all()
            msg_rows = (await s.execute(msg_stmt)).all()
            hits = await episode_hits(s, ep_rows, [1.0 - float(r.d) for r in ep_rows])
        hits += [_message_hit(r, 1.0 - float(r.d)) for r in msg_rows]
        hits.sort(key=lambda h: (-h.score, -h.at.timestamp(), h.chat_id, h.message_id or 0))
        return hits[:limit]
