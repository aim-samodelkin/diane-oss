from datetime import UTC, datetime, time
from zoneinfo import ZoneInfo

import pytest

from diane.signals.policy import day_start, in_quiet_hours, order_items

MSK = ZoneInfo("Europe/Moscow")
NIGHT = (time(23, 0), time(8, 0))


@pytest.mark.parametrize(
    ("local", "quiet"),
    [
        (time(23, 0), True),
        (time(2, 30), True),
        (time(7, 59), True),
        (time(8, 0), False),
        (time(12, 0), False),
        (time(22, 59), False),
    ],
)
def test_quiet_hours_across_midnight(local: time, quiet: bool) -> None:
    assert in_quiet_hours(local, *NIGHT) is quiet


def test_quiet_hours_same_day_window() -> None:
    start, end = time(1, 0), time(5, 0)
    assert in_quiet_hours(time(1, 0), start, end)
    assert in_quiet_hours(time(4, 59), start, end)
    assert not in_quiet_hours(time(5, 0), start, end)
    assert not in_quiet_hours(time(23, 0), start, end)


def test_no_quiet_hours_when_start_equals_end() -> None:
    assert not in_quiet_hours(time(3, 0), time(0, 0), time(0, 0))


def test_day_start_is_local_midnight() -> None:
    # 20:30 UTC = 23:30 МСК 15.11 → полночь 15.11 МСК = 21:00 UTC 14.11
    now = datetime(2026, 11, 15, 20, 30, tzinfo=UTC)
    assert day_start(now, MSK) == datetime(2026, 11, 14, 21, 0, tzinfo=UTC)
    # 21:30 UTC = 00:30 МСК 16.11 → уже новые сутки
    now = datetime(2026, 11, 15, 21, 30, tzinfo=UTC)
    assert day_start(now, MSK) == datetime(2026, 11, 15, 21, 0, tzinfo=UTC)


def test_order_items_puts_waiting_on_me_first() -> None:
    items = [
        (1, "decision", True),
        (2, "promise_theirs", True),
        (3, "promise_mine", True),
        (4, "deadline", True),
        (5, "question_to_me", True),
        (6, "request_to_me", True),
        (7, "request_to_me", True),
    ]
    assert order_items(items) == [6, 7, 5, 4, 3, 2, 1]


def test_order_items_own_before_reseen_of_same_type() -> None:
    items = [(1, "request_to_me", False), (9, "request_to_me", True), (5, "decision", True)]
    assert order_items(items) == [9, 1, 5]
