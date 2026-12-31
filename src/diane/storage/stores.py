"""Все хранилища на одном движке базы: для процессов worker и bot."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from diane.config import Settings
from diane.db import create_engine, create_session_factory
from diane.storage.agent import AgentRepo
from diane.storage.alerts import AlertsRepo
from diane.storage.cards import CardRepo
from diane.storage.items import ItemsRepo
from diane.storage.ops import OpsRepo
from diane.storage.people import PeopleRepo
from diane.storage.processing import ProcessingRepo
from diane.storage.reports import ReportsRepo
from diane.storage.search import SearchRepo


@dataclass(frozen=True)
class Stores:
    processing: ProcessingRepo
    items: ItemsRepo
    reports: ReportsRepo
    ops: OpsRepo
    people: PeopleRepo
    search: SearchRepo
    agent: AgentRepo
    alerts: AlertsRepo | None = None
    cards: CardRepo | None = None


@asynccontextmanager
async def open_stores(settings: Settings) -> AsyncIterator[Stores]:
    engine = create_engine(settings.database_url.get_secret_value())
    try:
        sf = create_session_factory(engine)
        yield Stores(
            processing=ProcessingRepo(sf),
            cards=CardRepo(sf),
            items=ItemsRepo(sf),
            reports=ReportsRepo(sf),
            ops=OpsRepo(sf),
            people=PeopleRepo(sf),
            search=SearchRepo(sf),
            agent=AgentRepo(sf),
            alerts=AlertsRepo(sf),
        )
    finally:
        await engine.dispose()
