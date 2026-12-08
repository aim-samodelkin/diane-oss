from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from boto3.exceptions import S3UploadFailedError

from diane.config import Settings
from diane.ops import backup
from diane.ops.backup import BackupError, backup_key, pg_conn, restore, run_backup, select_to_delete

TZ = "Europe/Moscow"


def _key(dt: datetime) -> str:
    return backup_key(dt)


def _daily(start: datetime, days: int) -> list[str]:
    # по одному бэкапу в 01:00 UTC (04:00 МСК) каждый день
    return [_key(start + timedelta(days=i)) for i in range(days)]


def test_backup_key_format() -> None:
    assert backup_key(datetime(2026, 11, 13, 1, 2, 3, tzinfo=UTC)) == (
        "db/diane-20261113-010203.dump.age"
    )


def test_retention_keeps_14_daily() -> None:
    # 2026-11-02 — понедельник; 30 дней → воскресенья есть, поэтому keep_weekly=0
    keys = _daily(datetime(2026, 11, 2, 1, 0, tzinfo=UTC), 30)
    deleted = select_to_delete(keys, keep_daily=14, keep_weekly=0, tz=TZ)
    assert sorted(deleted) == sorted(keys[:16])


def test_retention_keeps_8_sundays_beyond_daily_window() -> None:
    keys = _daily(datetime(2026, 7, 1, 1, 0, tzinfo=UTC), 120)
    deleted = set(select_to_delete(keys, keep_daily=14, keep_weekly=8, tz=TZ))
    kept = [k for k in keys if k not in deleted]
    last14 = keys[-14:]
    old = [k for k in kept if k not in last14]
    sundays_old = [k for k in keys[:-14] if datetime.strptime(k[9:17], "%Y%m%d").weekday() == 6]
    # недельные считаются по всем воскресеньям; 2 из 8 последних — внутри окна 14 дней
    assert set(last14) <= set(kept)
    assert set(old) <= set(sundays_old)
    assert len(set(old) | {k for k in last14 if k in sundays_old}) <= 8
    assert len(kept) == 14 + 6


def test_retention_ignores_foreign_keys() -> None:
    keys = [*_daily(datetime(2026, 11, 1, 1, 0, tzinfo=UTC), 20), "db/manual-export.sql"]
    deleted = select_to_delete(keys, keep_daily=14, keep_weekly=0, tz=TZ)
    assert "db/manual-export.sql" not in deleted


def test_retention_keeps_latest_of_same_day() -> None:
    early = _key(datetime(2026, 11, 13, 1, 0, tzinfo=UTC))
    late = _key(datetime(2026, 11, 13, 9, 0, tzinfo=UTC))
    deleted = select_to_delete([early, late], keep_daily=14, keep_weekly=8, tz=TZ)
    assert deleted == [early]


class FailingStorage:
    def __init__(self) -> None:
        self.deleted: list[str] = []

    def upload(self, path: Path, key: str) -> None:
        # так boto3 сообщает об отказе S3 при upload_file
        raise S3UploadFailedError("s3 down")

    def download(self, key: str, path: Path) -> None:
        path.write_bytes(b"enc")

    def list_keys(self, prefix: str) -> list[str]:
        return []

    def delete(self, keys: list[str]) -> None:
        self.deleted.extend(keys)


def test_backup_upload_failure_exits_nonzero_and_cleans_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_dump(url: str, out: Path) -> None:
        out.write_bytes(b"dump")

    def fake_encrypt(src: Path, dst: Path, recipient: str) -> None:
        dst.write_bytes(b"enc")

    monkeypatch.setattr(backup, "pg_dump", fake_dump)
    monkeypatch.setattr(backup, "age_encrypt", fake_encrypt)
    monkeypatch.setattr(backup.tempfile, "tempdir", str(tmp_path))
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url="postgresql+asyncpg://u:p@db:5432/diane",  # type: ignore[arg-type]
        backup_age_recipient="age1test",
        s3_bucket="b",
    )
    storage = FailingStorage()
    with pytest.raises(BackupError):
        run_backup(settings, storage, datetime(2026, 11, 13, 1, 0, tzinfo=UTC))
    assert storage.deleted == []
    assert list(tmp_path.rglob("*")) == []


PW = "pw-very-secret-123"
URL = f"postgresql+asyncpg://diane:{PW}@postgres:5432/diane"


def _settings() -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url=URL,  # type: ignore[arg-type]
        backup_age_recipient="age1test",
        s3_bucket="b",
    )


def test_pg_conn_puts_password_in_env_not_args() -> None:
    args, env = pg_conn(URL)
    assert env == {"PGPASSWORD": PW}
    assert all(PW not in a for a in args)
    assert "--dbname=diane" in args
    assert "--host=postgres" in args


def test_pg_conn_overrides_database() -> None:
    args, _ = pg_conn(URL, dbname="restore_check")
    assert "--dbname=restore_check" in args


def test_restore_failure_raises_backup_error_without_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing_run(cmd: list[str], **kwargs: object) -> None:
        raise backup.subprocess.CalledProcessError(1, cmd, stderr=b"pg_restore: error")

    monkeypatch.setattr(backup.subprocess, "run", failing_run)
    with pytest.raises(BackupError) as e:
        restore(_settings(), FailingStorage(), "db/x.dump.age", tmp_path / "k", "restore_check")
    assert PW not in str(e.value)


def test_backup_beats_after_upload(monkeypatch: pytest.MonkeyPatch) -> None:
    beats: list[datetime] = []
    monkeypatch.setenv("DATABASE_URL", URL)
    monkeypatch.setattr(backup, "S3Storage", lambda s: object())
    monkeypatch.setattr(backup, "run_backup", lambda s, st, now: "db/key")
    assert backup.main(["run"], beat=lambda s, now: beats.append(now)) == 0
    assert len(beats) == 1


def test_backup_failure_does_not_beat(monkeypatch: pytest.MonkeyPatch) -> None:
    beats: list[datetime] = []

    def fail(s: object, st: object, now: object) -> str:
        raise BackupError("бэкап не выполнен")

    monkeypatch.setenv("DATABASE_URL", URL)
    monkeypatch.setattr(backup, "S3Storage", lambda s: object())
    monkeypatch.setattr(backup, "run_backup", fail)
    assert backup.main(["run"], beat=lambda s, now: beats.append(now)) == 1
    assert beats == []


def test_beat_error_keeps_success(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(s: object, now: object) -> None:
        raise OSError("db down")

    monkeypatch.setenv("DATABASE_URL", URL)
    monkeypatch.setattr(backup, "S3Storage", lambda s: object())
    monkeypatch.setattr(backup, "run_backup", lambda s, st, now: "db/key")
    assert backup.main(["run"], beat=broken) == 0
