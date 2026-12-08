"""Токены внешних агентов: выпуск, хеш и команда для сервера.

    python -m diane.api.tokens create NAME   # в stdout — только токен, один раз
    python -m diane.api.tokens list          # имя, права, даты; без хешей
    python -m diane.api.tokens revoke NAME   # отзыв действует сразу

Токен — `dia_` и 32 случайных байта. В базе — sha256 без соли: у случайного токена
энтропия 256 бит, перебор по хешу не грозит, а проверка — один поиск по индексу.
"""

import argparse
import asyncio
import hashlib
import re
import secrets
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Protocol

PREFIX = "dia_"
NAME = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")


def new_token() -> str:
    return PREFIX + secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class TokenRow(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def scope(self) -> str: ...
    @property
    def created_at(self) -> datetime: ...
    @property
    def last_used_at(self) -> datetime | None: ...
    @property
    def revoked_at(self) -> datetime | None: ...


class TokenStore(Protocol):
    async def create(self, name: str) -> str: ...

    async def list(self) -> Sequence[TokenRow]: ...

    async def revoke(self, name: str) -> bool: ...


def _name(value: str) -> str:
    if not NAME.match(value):
        raise argparse.ArgumentTypeError("имя: латиница в нижнем регистре, цифры, _ . -; до 64")
    return value


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m diane.api.tokens")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("create", help="новый токен на чтение").add_argument("name", type=_name)
    sub.add_parser("list", help="токены без хешей")
    sub.add_parser("revoke", help="отозвать токен").add_argument("name", type=_name)
    return p


def _fmt(d: datetime | None) -> str:
    return d.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC") if d is not None else "—"


async def run(argv: list[str], repo: TokenStore) -> int:
    """Сообщения — в stderr. В stdout только токен у `create` и таблица у `list`."""
    from diane.storage.tokens import TokenExists

    args = _parser().parse_args(argv)
    if args.cmd == "create":
        try:
            token = await repo.create(args.name)
        except TokenExists:
            print(
                f"имя {args.name} занято навсегда (и после отзыва): возьми другое,"
                f" например {args.name}2",
                file=sys.stderr,
            )
            return 1
        print(f"токен {args.name} создан (права: read); он показан один раз", file=sys.stderr)
        print(token)
        return 0
    if args.cmd == "list":
        for t in await repo.list():
            state = f"отозван {_fmt(t.revoked_at)}" if t.revoked_at else "действует"
            print(
                f"{t.name}\t{t.scope}\tсоздан {_fmt(t.created_at)}"
                f"\tиспользован {_fmt(t.last_used_at)}\t{state}"
            )
        return 0
    if await repo.revoke(args.name):
        print(f"токен {args.name} отозван", file=sys.stderr)
        return 0
    print(f"действующего токена {args.name} нет", file=sys.stderr)
    return 1


async def _main(argv: list[str]) -> int:
    from diane.config import get_settings
    from diane.db import create_engine, create_session_factory
    from diane.storage.tokens import TokensRepo

    engine = create_engine(get_settings().database_url.get_secret_value())
    try:
        return await run(argv, TokensRepo(create_session_factory(engine)))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(_main(sys.argv[1:])))
