"""Сборка итога: данные окна → «Главное» → вёрстка. Без отправки."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Literal, Protocol
from zoneinfo import ZoneInfo

from diane.config import Settings
from diane.llm.budget import BudgetedLLM
from diane.reports.highlights import summarize
from diane.reports.render import Rendered, ReportData, render
from diane.reports.template import ReportTemplate
from diane.views import EpisodeBrief, ItemView, StaleItem


class ReportSource(Protocol):
    """Часть `ReportsRepo`, нужная сборке."""

    async def episodes(
        self,
        start: datetime,
        end: datetime,
        lookback_since: datetime,
        min_importance: int,
        limit: int,
    ) -> list[EpisodeBrief]: ...

    async def new_items(
        self, start: datetime, end: datetime, lookback_since: datetime
    ) -> list[ItemView]: ...

    async def stale_items(
        self, today: date, start: datetime, end: datetime, limit: int
    ) -> list[StaleItem]: ...

    async def open_count(self) -> int: ...


@dataclass
class ReportDeps:
    reports: ReportSource
    llm: BudgetedLLM
    settings: Settings
    template: ReportTemplate


@dataclass(frozen=True)
class BuiltReport:
    rendered: Rendered
    model: str | None
    cost: Decimal
    episodes: int

    @property
    def empty(self) -> bool:
        return self.rendered.empty


async def build_report(
    kind: Literal["daily", "today"], start: datetime, end: datetime, deps: ReportDeps
) -> BuiltReport:
    s = deps.settings
    tz = ZoneInfo(s.timezone)
    lookback = start - timedelta(hours=s.report_lookback_hours)
    episodes = await deps.reports.episodes(
        start, end, lookback, s.report_min_importance, s.report_max_episodes
    )
    new_items = await deps.reports.new_items(start, end, lookback)
    stale = await deps.reports.stale_items(
        end.astimezone(tz).date(), start, end, s.report_stale_limit
    )
    open_count = await deps.reports.open_count()
    lines, model, cost = await summarize(episodes, deps.llm, s)
    data = ReportData(
        kind=kind,
        start=start,
        end=end,
        tz=tz,
        highlights=lines,
        new_items=new_items,
        stale=stale,
        open_count=open_count,
        episodes=len(episodes),
    )
    rendered = render(deps.template, data, s.webapp_url)
    return BuiltReport(rendered, model, cost, len(episodes))
