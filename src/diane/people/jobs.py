"""Задачи этапа 5 по расписанию: пересчёт статистики, недельная сводка, карточки.

Каждый шаг сам решает, пора ли (`people.schedule`), и отмечает выполненный слот в
`job_runs`. В лог — только счётчики.
"""

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Literal, Protocol
from zoneinfo import ZoneInfo

from diane.config import Settings
from diane.llm.budget import BudgetedLLM
from diane.notify import RichNotifier
from diane.people.memory import MemoryRepo, update_cards
from diane.people.schedule import daily_due, weekly_due
from diane.people.stats import Msg, compute, rank_important
from diane.people.weekly import PersonRow, WeeklyTemplate, render_weekly, select_lists
from diane.storage.people import StatsRow

log = logging.getLogger(__name__)

STATS_JOB = "people_stats"
WEEKLY_JOB = "weekly"
MEMORY_JOB = "memory"
WEEK = timedelta(days=7)


class StatsStore(Protocol):
    async def stats_rows(self, since: datetime) -> dict[int, list[Msg]]: ...

    async def save_stats(self, rows: dict[int, StatsRow], now: datetime) -> None: ...

    async def last_slot(self, name: str) -> datetime | None: ...

    async def mark_run(self, name: str, slot: datetime, now: datetime) -> None: ...


async def recompute_stats(store: StatsStore, s: Settings, now: datetime) -> tuple[int, int]:
    """contact_stats заново по всей истории. Возвращает (людей, важных автоматически)."""
    rows = await store.stats_rows(now - timedelta(days=s.stats_history_days))
    gap = timedelta(hours=s.stats_dialog_gap_hours)
    stats = {chat_id: compute(msgs, now, gap) for chat_id, msgs in rows.items()}
    ranked = rank_important(stats, s.people_top_n, s.people_min_messages)
    await store.save_stats({c: (stats[c], *ranked[c]) for c in stats}, now)
    important = sum(1 for _, imp in ranked.values() if imp)
    log.info("статистика людей: людей %d, важных автоматически %d", len(stats), important)
    return len(stats), important


async def stats_step(store: StatsStore, s: Settings, now: datetime) -> tuple[int, int] | None:
    """Пересчёт раз в день в STATS_TIME. None — не пора."""
    slot = daily_due(now, await store.last_slot(STATS_JOB), s.stats_time, ZoneInfo(s.timezone))
    if slot is None:
        return None
    result = await recompute_stats(store, s, now)
    await store.mark_run(STATS_JOB, slot, now)
    return result


class WeeklyStore(StatsStore, Protocol):
    async def person_rows(self) -> list[PersonRow]: ...

    async def item_counts(self, today: date) -> tuple[int, int]: ...


class WeeklyReports(Protocol):
    async def save(
        self,
        kind: str,
        start: datetime,
        end: datetime,
        text: str,
        item_ids: list[int],
        model: str | None,
        cost: Decimal,
    ) -> int: ...

    async def mark_sent(self, report_id: int, message_id: int | None) -> None: ...

    async def bump_attempt(self, report_id: int, now: datetime) -> None: ...


@dataclass
class WeeklyJob:
    store: WeeklyStore
    reports: WeeklyReports
    notifier: RichNotifier
    settings: Settings
    template: WeeklyTemplate


@dataclass(frozen=True)
class WeeklyResult:
    sent: bool
    stale: int
    dropped: int
    unanswered: int


async def send_weekly(job: WeeklyJob, now: datetime) -> WeeklyResult:
    """Сводка сейчас: свежая статистика, три списка, сохранение, отправка.

    Не ушла — остаётся в `daily_reports` неотправленной, её повторит общий повтор итогов.
    Слот расписания здесь не отмечается (ручной запуск его не сдвигает).
    """
    s = job.settings
    tz = ZoneInfo(s.timezone)
    await recompute_stats(job.store, s, now)
    lists = select_lists(await job.store.person_rows(), now, s)
    open_items, overdue = await job.store.item_counts(now.astimezone(tz).date())
    text = render_weekly(lists, open_items, overdue, now, job.template, tz)
    report_id = await job.reports.save("weekly", now - WEEK, now, text, [], None, Decimal(0))
    message_id = await job.notifier.send_rich(text, None)
    if message_id is None:
        await job.reports.bump_attempt(report_id, now)
        log.warning("сводка %s: не отправлена, повторим", report_id)
    else:
        await job.reports.mark_sent(report_id, message_id)
    result = WeeklyResult(
        message_id is not None, len(lists.stale), len(lists.dropped), len(lists.unanswered)
    )
    log.info(
        "сводка %s: давно %d, упало %d, не ответил %d, отправлена %s",
        report_id,
        result.stale,
        result.dropped,
        result.unanswered,
        result.sent,
    )
    return result


async def weekly_step(job: WeeklyJob, now: datetime) -> Literal["sent", "built_unsent"] | None:
    """Сводка в WEEKLY_DAY и WEEKLY_TIME. None — не пора или уже собрана за этот слот."""
    s = job.settings
    last = await job.store.last_slot(WEEKLY_JOB)
    slot = weekly_due(now, last, s.weekly_day, s.weekly_time, ZoneInfo(s.timezone))
    if slot is None:
        return None
    result = await send_weekly(job, now)
    # сохранена — слот выполнен, даже если не ушла: отправку доделает повтор
    await job.store.mark_run(WEEKLY_JOB, slot, now)
    return "sent" if result.sent else "built_unsent"


class PeopleStore(WeeklyStore, MemoryRepo, Protocol):
    """Всё хранилище этапа 5 (PeopleRepo)."""


async def memory_step(
    store: PeopleStore, llm: BudgetedLLM, s: Settings, now: datetime
) -> dict[str, int] | None:
    """Карточки раз в день в MEMORY_TIME. None — не пора.

    Слот отмечается и когда бюджет или модель остановили прогон: остальное — завтра.
    """
    slot = daily_due(now, await store.last_slot(MEMORY_JOB), s.memory_time, ZoneInfo(s.timezone))
    if slot is None:
        return None
    counts = await update_cards(store, llm, s, now)
    await store.mark_run(MEMORY_JOB, slot, now)
    return counts
