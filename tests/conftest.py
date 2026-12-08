import os
import subprocess
import sys
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy import text

from diane.db import create_engine, create_session_factory
from diane.storage.alerts import AlertsRepo
from diane.storage.items import ItemsRepo
from diane.storage.miniapp import MiniAppRepo
from diane.storage.ops import OpsRepo
from diane.storage.processing import ProcessingRepo
from diane.storage.repo import Repo
from diane.storage.reports import ReportsRepo

_TABLES = (
    "episode_embeddings, message_embeddings, api_requests, api_tokens, alerts,"
    " job_runs, memory_chats, memory_people, contact_stats, meta_backfill_state, message_meta,"
    " ops_incidents, heartbeats, daily_reports, feedback, llm_calls, items, message_edits,"
    " messages, episodes, backfill_state, people, chats"
)


@pytest.fixture(scope="session")
def migrated_db_url() -> str:
    """Один раз за сессию: `alembic upgrade head` на TEST_DATABASE_URL."""
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("нужен TEST_DATABASE_URL")
    subprocess.run(  # noqa: S603
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        check=True,
        env={**os.environ, "DATABASE_URL": url},
    )
    return url


@pytest_asyncio.fixture
async def repo(migrated_db_url: str) -> AsyncIterator[Repo]:
    """Repo на чистых таблицах: TRUNCATE перед каждым тестом."""
    engine = create_engine(migrated_db_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text(f"TRUNCATE {_TABLES} CASCADE"))
        yield Repo(create_session_factory(engine))
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def prepo(repo: Repo) -> ProcessingRepo:
    """ProcessingRepo на той же (уже очищенной) базе, что и `repo`."""
    return ProcessingRepo(repo._sf)  # noqa: SLF001


@pytest_asyncio.fixture
async def irepo(repo: Repo) -> ItemsRepo:
    return ItemsRepo(repo._sf)  # noqa: SLF001


@pytest_asyncio.fixture
async def rrepo(repo: Repo) -> ReportsRepo:
    return ReportsRepo(repo._sf)  # noqa: SLF001


@pytest_asyncio.fixture
async def orepo(repo: Repo) -> OpsRepo:
    return OpsRepo(repo._sf)  # noqa: SLF001


@pytest_asyncio.fixture
async def arepo(repo: Repo) -> AlertsRepo:
    return AlertsRepo(repo._sf)  # noqa: SLF001


@pytest_asyncio.fixture
async def mrepo(repo: Repo) -> MiniAppRepo:
    return MiniAppRepo(repo._sf)  # noqa: SLF001
