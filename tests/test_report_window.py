from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from diane.reports.window import due_slot, window_start

MSK = ZoneInfo("Europe/Moscow")
AT = time(21, 0)


def _msk(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 11, day, hour, minute, tzinfo=MSK)


def test_due_slot_before_time_is_none() -> None:
    assert due_slot(_msk(14, 20, 59), _msk(13, 21), AT, MSK) is None


def test_due_slot_at_time() -> None:
    now = _msk(14, 21, 0) + timedelta(seconds=30)
    assert due_slot(now, _msk(13, 21), AT, MSK) == _msk(14, 21)


def test_due_slot_already_done() -> None:
    assert due_slot(_msk(14, 22), _msk(14, 21), AT, MSK) is None


def test_due_slot_after_downtime() -> None:
    assert due_slot(_msk(15, 2), _msk(12, 21), AT, MSK) == _msk(14, 21)


def test_due_slot_first_run() -> None:
    assert due_slot(_msk(14, 21, 5), None, AT, MSK) == _msk(14, 21)
    # первая выкатка в 18:00 — вчерашний итог не шлём, ждём сегодняшние 21:00
    assert due_slot(_msk(14, 18), None, AT, MSK) is None


def test_due_slot_utc_now() -> None:
    now = datetime(2026, 11, 14, 18, 1, tzinfo=UTC)  # 21:01 MSK
    assert due_slot(now, _msk(13, 21), AT, MSK) == _msk(14, 21)


def test_first_window_is_24h() -> None:
    assert window_start(None, _msk(14, 21)) == _msk(13, 21)
    assert window_start(_msk(12, 21), _msk(14, 21)) == _msk(12, 21)
