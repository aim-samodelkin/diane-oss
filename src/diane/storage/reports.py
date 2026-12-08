"""ReportsRepo: данные окна итога (эпизоды, пункты, «Висит») и хранение итогов.

Тексты эпизодов и пунктов идут только в итог владельцу. В логи их не пишем.
"""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from diane.storage.items import to_view
from diane.storage.models import Chat, DailyReport, Episode, Item
from diane.views import EpisodeBrief, ItemView, StaleItem, StaleReason

_TYPE_ORDER = sa.case(
    {
        "promise_mine": 0,
        "promise_theirs": 1,
        "request_to_me": 2,
        "question_to_me": 3,
        "decision": 4,
        "deadline": 5,
    },
    value=Item.type,
    else_=9,
)


@dataclass(frozen=True)
class StoredReport:
    id: int
    kind: str
    text: str
    item_ids: list[int]
    window_end: datetime
    attempts: int = 0
    last_attempt_at: datetime | None = None


class ReportsRepo:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def last_end(self, kind: str = "daily") -> datetime | None:
        """Конец окна последнего итога этого вида (отправлен он или нет)."""
        async with self._sf() as s:
            return (
                await s.execute(
                    sa.select(sa.func.max(DailyReport.window_end)).where(DailyReport.kind == kind)
                )
            ).scalar()

    async def episodes(
        self,
        start: datetime,
        end: datetime,
        lookback_since: datetime,
        min_importance: int,
        limit: int,
    ) -> list[EpisodeBrief]:
        """Эпизоды, разобранные в окне, не старше `lookback_since`, по важности."""
        stmt = (
            sa.select(Episode, Chat.title)
            .join(Chat, Chat.id == Episode.chat_id)
            .where(
                Episode.status == "analyzed",
                Episode.analyzed_at >= start,
                Episode.analyzed_at < end,
                Episode.end_at >= lookback_since,
                Episode.importance >= min_importance,
            )
            .order_by(Episode.importance.desc(), Episode.end_at.desc(), Episode.id.desc())
            .limit(limit)
        )
        async with self._sf() as s:
            return [
                EpisodeBrief(
                    id=ep.id,
                    chat_title=title,
                    importance=ep.importance or 0,
                    summary=ep.summary or "",
                    importance_reason=ep.importance_reason or "",
                )
                for ep, title in await s.execute(stmt)
            ]

    async def new_items(
        self, start: datetime, end: datetime, lookback_since: datetime
    ) -> list[ItemView]:
        """Открытые пункты, заведённые в окне, из эпизодов не старше `lookback_since`."""
        stmt = (
            sa.select(Item, Chat.title, Episode.end_at)
            .join(Chat, Chat.id == Item.chat_id)
            .join(Episode, Episode.id == Item.episode_id)
            .where(
                Item.status == "open",
                Item.created_at >= start,
                Item.created_at < end,
                Episode.end_at >= lookback_since,
            )
            .order_by(_TYPE_ORDER, Item.created_at, Item.id)
        )
        async with self._sf() as s:
            return [to_view(i, title, seen) for i, title, seen in await s.execute(stmt)]

    async def stale_items(
        self, today: date, start: datetime, end: datetime, limit: int
    ) -> list[StaleItem]:
        """«Висит»: открытые пункты не из этого окна — просроченные, вернувшиеся после
        «Отложить» в окне, те, что модель считает выполненными. Пункт — один раз."""
        overdue = Item.due_date < today
        woke = sa.and_(Item.snoozed_until >= start, Item.snoozed_until < end)
        hint = Item.suggested_done_episode_id.is_not(None)
        rank = sa.case((overdue, 0), (woke, 1), else_=2)
        stmt = (
            sa.select(Item, Chat.title, Episode.end_at, rank.label("rank"))
            .join(Chat, Chat.id == Item.chat_id)
            .join(Episode, Episode.id == Item.episode_id)
            .where(
                Item.status == "open",
                sa.not_(sa.and_(Item.created_at >= start, Item.created_at < end)),
                sa.or_(overdue, woke, hint),
            )
            .order_by(rank, Item.id)
            .limit(limit)
        )
        reasons: tuple[StaleReason, ...] = ("overdue", "woke", "done_hint")
        async with self._sf() as s:
            return [
                StaleItem(to_view(i, title, seen), reasons[int(r)])
                for i, title, seen, r in await s.execute(stmt)
            ]

    async def open_count(self) -> int:
        async with self._sf() as s:
            n = (
                await s.execute(sa.select(sa.func.count()).where(Item.status == "open"))
            ).scalar_one()
        return int(n)

    async def save(
        self,
        kind: str,
        start: datetime,
        end: datetime,
        text: str,
        item_ids: list[int],
        model: str | None,
        cost: Decimal,
    ) -> int:
        async with self._sf() as s, s.begin():
            report = DailyReport(
                kind=kind,
                window_start=start,
                window_end=end,
                text=text,
                item_ids=item_ids,
                model=model,
                cost_usd=cost,
            )
            s.add(report)
            await s.flush()
            return report.id

    async def mark_sent(self, report_id: int, message_id: int | None) -> None:
        async with self._sf() as s, s.begin():
            await s.execute(
                sa.update(DailyReport)
                .where(DailyReport.id == report_id)
                .values(sent_at=sa.func.now(), message_id=message_id)
            )

    async def bump_attempt(self, report_id: int, now: datetime) -> None:
        async with self._sf() as s, s.begin():
            await s.execute(
                sa.update(DailyReport)
                .where(DailyReport.id == report_id)
                .values(send_attempts=DailyReport.send_attempts + 1, last_attempt_at=now)
            )

    async def unsent(self, since: datetime, max_attempts: int) -> list[StoredReport]:
        """Итоги дня и недельные сводки, собранные после `since`, но не отправленные
        (меньше `max_attempts` попыток)."""
        stmt = (
            sa.select(DailyReport)
            .where(
                DailyReport.kind.in_(["daily", "weekly"]),
                DailyReport.sent_at.is_(None),
                DailyReport.created_at >= since,
                DailyReport.send_attempts < max_attempts,
            )
            .order_by(DailyReport.id)
        )
        async with self._sf() as s:
            rows = (await s.execute(stmt)).scalars().all()
        return [
            StoredReport(
                r.id,
                r.kind,
                r.text,
                _ids(r.item_ids),
                r.window_end,
                r.send_attempts,
                r.last_attempt_at,
            )
            for r in rows
        ]


def _ids(raw: list[Any]) -> list[int]:
    return [int(x) for x in raw]
