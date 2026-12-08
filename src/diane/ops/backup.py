"""Бэкап базы: pg_dump → age → S3, ротация 14 дневных + 8 воскресных.

    python -m diane.ops.backup run
    python -m diane.ops.backup restore <key> --identity <файл ключа age> --target-db <база>

Незашифрованный дамп живёт только во временном каталоге и удаляется в любом случае.
"""

import argparse
import logging
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Protocol
from zoneinfo import ZoneInfo

from boto3.exceptions import Boto3Error
from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy.engine import make_url

from diane.config import Settings

log = logging.getLogger(__name__)

PREFIX = "db/"
KEY_RE = re.compile(r"^db/diane-(\d{8})-(\d{6})\.dump\.age$")


class BackupError(RuntimeError):
    pass


# Ошибки, которые значат «бэкап не удался»: файлы, внешние команды, S3.
FAILURES = (OSError, subprocess.CalledProcessError, Boto3Error, BotoCoreError, ClientError)


class Storage(Protocol):
    def upload(self, path: Path, key: str) -> None: ...
    def download(self, key: str, path: Path) -> None: ...
    def list_keys(self, prefix: str) -> list[str]: ...
    def delete(self, keys: list[str]) -> None: ...


def backup_key(now: datetime) -> str:
    return now.astimezone(UTC).strftime("db/diane-%Y%m%d-%H%M%S.dump.age")


def _parse(key: str) -> datetime | None:
    m = KEY_RE.match(key)
    if not m:
        return None
    return datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S").replace(tzinfo=UTC)


def select_to_delete(keys: list[str], keep_daily: int, keep_weekly: int, tz: str) -> list[str]:
    """Что удалить. Ключи чужого формата не трогаем."""
    zone = ZoneInfo(tz)
    latest_per_day: dict[date, tuple[datetime, str]] = {}
    ours: list[str] = []
    for key in keys:
        ts = _parse(key)
        if ts is None:
            continue
        ours.append(key)
        day = ts.astimezone(zone).date()
        if day not in latest_per_day or ts > latest_per_day[day][0]:
            latest_per_day[day] = (ts, key)

    days = sorted(latest_per_day, reverse=True)
    keep = {latest_per_day[d][1] for d in days[:keep_daily]}
    sundays = [d for d in days if d.weekday() == 6]
    keep |= {latest_per_day[d][1] for d in sundays[:keep_weekly]}
    return [k for k in ours if k not in keep]


def pg_conn(url: str, dbname: str | None = None) -> tuple[list[str], dict[str, str]]:
    """Аргументы подключения для pg_dump/pg_restore. Пароль — только в env (PGPASSWORD),
    чтобы его не было видно в `ps` и в тексте CalledProcessError."""
    u = make_url(url)
    args = [
        f"--host={u.host}",
        f"--port={u.port or 5432}",
        f"--username={u.username}",
        f"--dbname={dbname or u.database}",
    ]
    return args, {"PGPASSWORD": u.password or ""}


def _run(cmd: list[str], extra_env: dict[str, str] | None = None) -> None:
    env = {**os.environ, **(extra_env or {})}
    subprocess.run(cmd, check=True, capture_output=True, env=env)  # noqa: S603


def _fail(stage: str, e: BaseException) -> BackupError:
    """Ошибка с понятной причиной. stderr pg_dump/age паролей не содержит: пароль в env."""
    detail = type(e).__name__
    if isinstance(e, subprocess.CalledProcessError) and e.stderr:
        detail += ": " + e.stderr.decode(errors="replace").strip()[-500:]
    return BackupError(f"{stage}: {detail}")


def pg_dump(url: str, out: Path) -> None:
    args, env = pg_conn(url)
    _run(["pg_dump", "--format=custom", f"--file={out}", *args], env)  # noqa: S607


def age_encrypt(src: Path, dst: Path, recipient: str) -> None:
    _run(["age", "--recipient", recipient, "--output", str(dst), str(src)])  # noqa: S607


def run_backup(settings: Settings, storage: Storage, now: datetime) -> str:
    if not settings.backup_age_recipient or not settings.s3_bucket:
        raise BackupError("не заданы BACKUP_AGE_RECIPIENT и/или S3_BUCKET")
    key = backup_key(now)
    with tempfile.TemporaryDirectory(prefix="diane-backup-") as tmp:
        dump = Path(tmp) / "diane.dump"
        enc = Path(tmp) / "diane.dump.age"
        try:
            pg_dump(settings.database_url.get_secret_value(), dump)
            age_encrypt(dump, enc, settings.backup_age_recipient)
            dump.unlink()
            storage.upload(enc, key)
        except FAILURES as e:
            raise _fail("бэкап не выполнен", e) from None
    to_delete = select_to_delete(
        storage.list_keys(PREFIX),
        settings.backup_keep_daily,
        settings.backup_keep_weekly,
        settings.timezone,
    )
    if to_delete:
        storage.delete(to_delete)
    log.info("backup uploaded: %s, deleted old: %d", key, len(to_delete))
    return key


class S3Storage:
    def __init__(self, settings: Settings) -> None:
        import boto3

        if not (settings.s3_bucket and settings.s3_access_key and settings.s3_secret_key):
            raise BackupError("не заданы S3_BUCKET, S3_ACCESS_KEY, S3_SECRET_KEY")
        self.bucket = settings.s3_bucket
        self.client = boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint,
            region_name=settings.s3_region,
            aws_access_key_id=settings.s3_access_key.get_secret_value(),
            aws_secret_access_key=settings.s3_secret_key.get_secret_value(),
        )

    def upload(self, path: Path, key: str) -> None:
        self.client.upload_file(str(path), self.bucket, key)

    def download(self, key: str, path: Path) -> None:
        self.client.download_file(self.bucket, key, str(path))

    def list_keys(self, prefix: str) -> list[str]:
        keys: list[str] = []
        for page in self.client.get_paginator("list_objects_v2").paginate(
            Bucket=self.bucket, Prefix=prefix
        ):
            keys += [o["Key"] for o in page.get("Contents", []) if "Key" in o]
        return keys

    def delete(self, keys: list[str]) -> None:
        for i in range(0, len(keys), 1000):
            self.client.delete_objects(
                Bucket=self.bucket,
                Delete={"Objects": [{"Key": k} for k in keys[i : i + 1000]]},
            )


def restore(settings: Settings, storage: Storage, key: str, identity: Path, target_db: str) -> None:
    """Скачать бэкап, расшифровать, залить в базу target_db на том же сервере Postgres."""
    with tempfile.TemporaryDirectory(prefix="diane-restore-") as tmp:
        enc = Path(tmp) / "diane.dump.age"
        dump = Path(tmp) / "diane.dump"
        args, env = pg_conn(settings.database_url.get_secret_value(), dbname=target_db)
        try:
            storage.download(key, enc)
            _run(["age", "--decrypt", "--identity", str(identity), "--output", str(dump), str(enc)])  # noqa: S607
            _run(["pg_restore", "--no-owner", *args, str(dump)], env)  # noqa: S607
        except FAILURES as e:
            raise _fail("восстановление не выполнено", e) from None


def record_beat(settings: Settings, now: datetime) -> None:
    """heartbeat «backup» в базе: по нему worker узнаёт, что бэкап давно не проходил."""
    import asyncio

    from diane.db import create_engine, create_session_factory
    from diane.storage.ops import upsert_heartbeat

    async def beat() -> None:
        engine = create_engine(settings.database_url.get_secret_value())
        try:
            await upsert_heartbeat(create_session_factory(engine), "backup", now)
        finally:
            await engine.dispose()

    asyncio.run(beat())


def main(
    argv: list[str] | None = None,
    beat: Callable[[Settings, datetime], None] = record_beat,
) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(prog="diane.ops.backup")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run", help="сделать бэкап и почистить старые")
    r = sub.add_parser("restore", help="восстановить бэкап в базу")
    r.add_argument("key")
    r.add_argument("--identity", type=Path, required=True, help="приватный ключ age")
    r.add_argument("--target-db", required=True, help="имя пустой базы для восстановления")
    args = parser.parse_args(argv)

    settings = Settings()
    try:
        if args.cmd == "run":
            now = datetime.now(UTC)
            run_backup(settings, S3Storage(settings), now)
            try:
                beat(settings, now)
            except Exception as e:
                # бэкап уже в S3; без heartbeat worker позже напишет «бэкап давно не проходил»
                log.warning("heartbeat бэкапа не записан: %s", type(e).__name__)
        else:
            restore(settings, S3Storage(settings), args.key, args.identity, args.target_db)
    except BackupError as e:
        log.error("%s", e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
