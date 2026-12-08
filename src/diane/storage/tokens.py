"""TokensRepo: токены внешних агентов и журнал их обращений.

В базе — только sha256 токена. Журнал — метод, шаблон пути, статус, время; без
запросов и текстов переписки.
"""

from dataclasses import dataclass
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from diane.api.tokens import new_token, token_hash
from diane.storage.models import ApiRequest, ApiToken


class TokenExists(Exception):
    """Имя токена занято (в том числе отозванным токеном)."""


@dataclass(frozen=True)
class TokenInfo:
    id: int
    name: str
    scope: str
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None


def _info(t: ApiToken) -> TokenInfo:
    return TokenInfo(t.id, t.name, t.scope, t.created_at, t.last_used_at, t.revoked_at)


class TokensRepo:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def create(self, name: str) -> str:
        """Новый токен на чтение. Возвращает сам токен — больше его нигде нет."""
        token = new_token()
        async with self._sf() as s:
            s.add(ApiToken(name=name, token_hash=token_hash(token), scope="read"))
            try:
                await s.commit()
            except IntegrityError:
                raise TokenExists(name) from None
        return token

    async def list(self) -> list[TokenInfo]:
        async with self._sf() as s:
            rows = await s.scalars(sa.select(ApiToken).order_by(ApiToken.id))
            return [_info(t) for t in rows]

    async def revoke(self, name: str) -> bool:
        """Отзыв действует на следующий запрос: кеша токенов нет."""
        async with self._sf() as s:
            result = await s.execute(
                sa.update(ApiToken)
                .where(ApiToken.name == name, ApiToken.revoked_at.is_(None))
                .values(revoked_at=sa.func.now())
                .returning(ApiToken.id)
            )
            revoked = result.first() is not None
            await s.commit()
        return revoked

    async def check(self, hashed: str, now: datetime) -> TokenInfo | None:
        """Действующий токен по хешу; заодно отмечает время последнего использования."""
        async with self._sf() as s:
            t = await s.scalar(
                sa.update(ApiToken)
                .where(ApiToken.token_hash == hashed, ApiToken.revoked_at.is_(None))
                .values(last_used_at=now)
                .returning(ApiToken)
            )
            info = _info(t) if t is not None else None
            await s.commit()
        return info

    async def log_request(
        self, token_id: int, method: str, route: str, status: int, duration_ms: int
    ) -> None:
        async with self._sf() as s:
            s.add(
                ApiRequest(
                    token_id=token_id,
                    method=method,
                    route=route,
                    status=status,
                    duration_ms=duration_ms,
                )
            )
            await s.commit()
