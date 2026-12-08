from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from diane.people.schedule import daily_due, weekly_due

MSK = ZoneInfo("Europe/Moscow")
AT = time(4, 0)
SUN = 6


def msk(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 11, day, hour, minute, tzinfo=MSK)  # 15.11.2026 — воскресенье


def test_daily_due_first_run_now() -> None:
    assert daily_due(msk(14, 12), None, AT, MSK) == msk(14, 4)
    assert daily_due(msk(14, 2), None, AT, MSK) == msk(13, 4)


def test_daily_due_once_per_slot() -> None:
    assert daily_due(msk(14, 12), msk(14, 4), AT, MSK) is None
    assert daily_due(msk(15, 4, 1), msk(14, 4), AT, MSK) == msk(15, 4)
    # после простоя — один слот, последний
    assert daily_due(msk(18, 9), msk(14, 4), AT, MSK) == msk(18, 4)


def test_weekly_due_sunday_20_moscow() -> None:
    last = msk(8, 20)
    assert weekly_due(msk(14, 23), last, SUN, time(20, 0), MSK) is None
    assert weekly_due(msk(15, 20, 5), last, SUN, time(20, 0), MSK) == msk(15, 20)
    assert weekly_due(msk(16, 2), last, SUN, time(20, 0), MSK) == msk(15, 20)
    assert weekly_due(msk(16, 2), msk(15, 20), SUN, time(20, 0), MSK) is None


def test_weekly_slot_in_utc_input() -> None:
    now = datetime(2026, 11, 15, 17, 1, tzinfo=UTC)  # 20:01 МСК
    assert weekly_due(now, msk(8, 20), SUN, time(20, 0), MSK) == msk(15, 20)


def test_weekly_first_run_grace() -> None:
    assert weekly_due(msk(17, 12), None, SUN, time(20, 0), MSK) is None
    assert weekly_due(msk(15, 20, 30), None, SUN, time(20, 0), MSK) == msk(15, 20)
    assert weekly_due(msk(15, 21, 30), None, SUN, time(20, 0), MSK) is None
    assert msk(15, 20) - timedelta(days=7) == msk(8, 20)
