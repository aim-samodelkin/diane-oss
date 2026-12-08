"""Подключение к PostgreSQL."""

import logging

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

log = logging.getLogger(__name__)


def create_engine(url: str) -> AsyncEngine:
    # hide_parameters: в тексте ошибок SQLAlchemy нет [parameters: ...] — там были бы
    # тексты сообщений и пункты.
    return create_async_engine(url, pool_pre_ping=True, hide_parameters=True)


async def check_db(engine: AsyncEngine) -> bool:
    """`SELECT 1`. Любая ошибка соединения — False, без исключения наружу."""
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except (SQLAlchemyError, OSError) as e:
        # в лог — только тип ошибки: текст может содержать адрес с паролем
        log.warning("db check failed: %s", type(e).__name__)
        return False
    return True


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)
