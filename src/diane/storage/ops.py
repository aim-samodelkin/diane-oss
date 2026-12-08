"""OpsRepo: heartbeat процессов, инциденты (простой, сбой задачи) и числа для /status.

Только числа, время и коды ошибок — без текстов переписки.
"""

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from diane.storage.items import hint_counts
from diane.storage.models import (
    Alert,
    BackfillState,
    DailyReport,
    Episode,
    Heartbeat,
    LLMCall,
    Message,
    OpsIncident,
)


@dataclass(frozen=True)
class Incident:
    id: int
    key: str
    opened_at: datetime
    resolved_at: datetime | None
    detail: str | None
    notified: bool
    resolved_notified: bool


@dataclass(frozen=True)
class StatusData:
    beats: dict[str, datetime]
    messages_hour: int
    last_message_at: datetime | None
    backfill_done: int
    backfill_total: int
    queue: int
    analyzed_today: int
    spent_today: Decimal
    spent_month: Decimal
    last_report_at: datetime | None
    incidents: list[str]
    hints: dict[str, int] = field(default_factory=dict)
    signals: dict[str, int] = field(default_factory=dict)  # сигналы за сегодня по статусам


async def _signal_counts(s: AsyncSession, day: datetime) -> dict[str, int]:
    """Сигналы для /status: отправлено с полуночи (как считает лимит), ждут отправки
    сейчас, сверх лимита и не ушли (Telegram отверг) — из заведённых с полуночи."""
    n = sa.func.count
    today = Alert.created_at >= day
    sent, pending, over, failed = (
        await s.execute(
            sa.select(
                n().filter(Alert.status == "sent", Alert.sent_at >= day),
                n().filter(Alert.status == "pending"),
                n().filter(Alert.status == "over_limit", today),
                n().filter(Alert.status == "failed", today),
            )
        )
    ).one()
    return {"sent": sent, "pending": pending, "over_limit": over, "failed": failed}


async def upsert_heartbeat(
    sf: async_sessionmaker[AsyncSession],
    name: str,
    at: datetime,
    detail: dict[str, Any] | None = None,
) -> None:
    ins = insert(Heartbeat).values(name=name, at=at, detail=detail or {})
    stmt = ins.on_conflict_do_update(
        index_elements=[Heartbeat.name], set_={"at": ins.excluded.at, "detail": ins.excluded.detail}
    )
    async with sf() as s, s.begin():
        await s.execute(stmt)


def _incident(r: OpsIncident) -> Incident:
    return Incident(
        r.id, r.key, r.opened_at, r.resolved_at, r.detail, r.notified, r.resolved_notified
    )


class OpsRepo:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def beat(self, name: str, now: datetime, detail: dict[str, Any] | None = None) -> None:
        await upsert_heartbeat(self._sf, name, now, detail)

    async def heartbeats(self) -> dict[str, datetime]:
        async with self._sf() as s:
            rows = await s.execute(sa.select(Heartbeat.name, Heartbeat.at))
        return {name: at for name, at in rows}

    async def open_incident(self, key: str, at: datetime, detail: str | None = None) -> bool:
        """Открывает инцидент. False — по этому ключу уже есть открытый."""
        stmt = (
            insert(OpsIncident)
            .values(key=key, opened_at=at, detail=detail)
            .on_conflict_do_nothing(
                index_elements=[OpsIncident.key], index_where=OpsIncident.resolved_at.is_(None)
            )
            .returning(OpsIncident.id)
        )
        async with self._sf() as s, s.begin():
            return (await s.execute(stmt)).scalar() is not None

    async def resolve(self, key: str, now: datetime) -> bool:
        stmt = (
            sa.update(OpsIncident)
            .where(OpsIncident.key == key, OpsIncident.resolved_at.is_(None))
            .values(resolved_at=now)
            .returning(OpsIncident.id)
        )
        async with self._sf() as s, s.begin():
            return (await s.execute(stmt)).scalar() is not None

    async def open_incidents(self) -> dict[str, Incident]:
        async with self._sf() as s:
            rows = (
                await s.execute(sa.select(OpsIncident).where(OpsIncident.resolved_at.is_(None)))
            ).scalars()
            return {r.key: _incident(r) for r in rows}

    async def pending(self, keys: set[str]) -> list[Incident]:
        """Инциденты этих ключей, о которых владелец ещё не узнал: открытие или восстановление."""
        stmt = (
            sa.select(OpsIncident)
            .where(
                OpsIncident.key.in_(sorted(keys)),
                sa.or_(
                    OpsIncident.notified.is_(False),
                    sa.and_(
                        OpsIncident.resolved_at.is_not(None),
                        OpsIncident.resolved_notified.is_(False),
                    ),
                ),
            )
            .order_by(OpsIncident.id)
        )
        async with self._sf() as s:
            return [_incident(r) for r in (await s.execute(stmt)).scalars()]

    async def mark_notified(self, incident_id: int, resolved: bool) -> None:
        values = {"notified": True, "resolved_notified": True} if resolved else {"notified": True}
        async with self._sf() as s, s.begin():
            await s.execute(
                sa.update(OpsIncident).where(OpsIncident.id == incident_id).values(**values)
            )

    async def status(self, now: datetime, tz: ZoneInfo) -> StatusData:
        local = now.astimezone(tz)
        day = datetime.combine(local.date(), time(), tzinfo=tz)
        month = datetime.combine(local.date().replace(day=1), time(), tzinfo=tz)

        def count(*where: sa.ColumnElement[bool]) -> sa.Select[int]:
            return sa.select(sa.func.count()).where(*where)

        async with self._sf() as s:
            beats = {n: at for n, at in await s.execute(sa.select(Heartbeat.name, Heartbeat.at))}
            hour = (await s.execute(count(Message.date >= now - timedelta(hours=1)))).scalar_one()
            last_msg = (await s.execute(sa.select(sa.func.max(Message.date)))).scalar()
            done, total = (
                await s.execute(
                    sa.select(sa.func.count().filter(BackfillState.done.is_(True)), sa.func.count())
                )
            ).one()
            queue = (await s.execute(count(Episode.status == "closed"))).scalar_one()
            analyzed = (
                await s.execute(count(Episode.status == "analyzed", Episode.analyzed_at >= day))
            ).scalar_one()

            async def spent(since: datetime) -> Decimal:
                q = sa.select(sa.func.coalesce(sa.func.sum(LLMCall.cost_usd), 0)).where(
                    LLMCall.created_at >= since
                )
                return Decimal((await s.execute(q)).scalar_one())

            spent_today = await spent(day)
            spent_month = await spent(month)
            last_report = (
                await s.execute(
                    sa.select(sa.func.max(DailyReport.sent_at)).where(DailyReport.kind == "daily")
                )
            ).scalar()
            incidents = (
                await s.execute(
                    sa.select(OpsIncident.key)
                    .where(OpsIncident.resolved_at.is_(None))
                    .order_by(OpsIncident.key)
                )
            ).scalars()
            return StatusData(
                beats=beats,
                messages_hour=int(hour),
                last_message_at=last_msg,
                backfill_done=int(done),
                backfill_total=int(total),
                queue=int(queue),
                analyzed_today=int(analyzed),
                spent_today=spent_today,
                spent_month=spent_month,
                last_report_at=last_report,
                incidents=list(incidents),
                hints=await hint_counts(s),
                signals=await _signal_counts(s, day),
            )
