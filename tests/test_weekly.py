from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from fakes import make_settings

from diane.people.stats import Stats
from diane.people.weekly import (
    PersonRow,
    WeeklyLists,
    load_weekly_template,
    render_weekly,
    select_lists,
)

NOW = datetime(2026, 11, 15, 17, 0, tzinfo=UTC)  # вс 20:00 МСК
MSK = ZoneInfo("Europe/Moscow")
S = make_settings()
TEMPLATE = load_weekly_template(Path("prompts/weekly_report.yaml"))


def stats(**kw: object) -> Stats:
    base = Stats(
        msgs_7d=0,
        msgs_30d=20,
        msgs_prev90=60,
        msgs_365d=300,
        out_365d=150,
        dialogs_365d=50,
        median_gap_days=5.0,
        started_by_me=0.5,
        last_contact_at=NOW - timedelta(days=1),
        last_incoming_at=NOW - timedelta(days=1),
        last_outgoing_at=NOW - timedelta(days=2),
        last_from_them=False,
    )
    return replace(base, **kw)  # type: ignore[arg-type]


def person(chat_id: int = 1, important: bool = True, **kw: object) -> PersonRow:
    st = {k: v for k, v in kw.items() if k in Stats.__dataclass_fields__}
    rest = {k: v for k, v in kw.items() if k not in st}
    base = PersonRow(
        chat_id=chat_id,
        name=f"Человек {chat_id}",
        label=None,
        is_bot=False,
        stats=stats(**st),
        important=important,
        last_text_question=False,
        open_ask_item=False,
    )
    return replace(base, **rest)  # type: ignore[arg-type]


def ids(rows: list[PersonRow]) -> list[int]:
    return [r.chat_id for r in rows]


def days_ago(d: float) -> datetime:
    return NOW - timedelta(days=d)


def test_stale_by_factor_and_min_days() -> None:
    rows = [
        person(1, median_gap_days=5.0, last_contact_at=days_ago(16)),
        person(2, median_gap_days=2.0, last_contact_at=days_ago(10)),  # меньше 14 дн.
        person(3, median_gap_days=None, last_contact_at=days_ago(60)),
        person(4, median_gap_days=10.0, last_contact_at=days_ago(25)),  # меньше 3 × 10
    ]
    assert ids(select_lists(rows, NOW, S).stale) == [1]


def test_stale_only_important() -> None:
    rows = [person(1, important=False, median_gap_days=5.0, last_contact_at=days_ago(30))]
    assert select_lists(rows, NOW, S).stale == []


def test_drop_below_half() -> None:
    rows = [person(1, msgs_30d=4, msgs_prev90=60), person(2, msgs_30d=12, msgs_prev90=60)]
    assert ids(select_lists(rows, NOW, S).dropped) == [1]


def test_drop_ignores_small_prev() -> None:
    rows = [person(1, msgs_30d=0, msgs_prev90=15)]
    assert select_lists(rows, NOW, S).dropped == []


def test_unanswered_window() -> None:
    def p(i: int, age: timedelta, from_them: bool = True) -> PersonRow:
        return person(
            i,
            important=False,
            last_from_them=from_them,
            last_incoming_at=NOW - age,
            last_contact_at=NOW - age,
            last_text_question=True,
        )

    rows = [
        p(1, timedelta(days=3)),
        p(2, timedelta(days=1)),
        p(3, timedelta(days=20)),
        p(4, timedelta(days=3), from_them=False),
    ]
    assert ids(select_lists(rows, NOW, S).unanswered) == [1]


def test_unanswered_needs_question_or_item() -> None:
    base = {
        "important": False,
        "last_from_them": True,
        "last_incoming_at": days_ago(3),
        "last_contact_at": days_ago(3),
    }
    rows = [
        person(1, **base),
        person(2, last_text_question=True, **base),
        person(3, open_ask_item=True, **base),
    ]
    assert ids(select_lists(rows, NOW, S).unanswered) == [2, 3]


def test_bots_and_ignored_excluded_everywhere() -> None:
    bad = {
        "median_gap_days": 5.0,
        "last_contact_at": days_ago(30),
        "msgs_30d": 0,
        "msgs_prev90": 90,
        "last_from_them": True,
        "last_incoming_at": days_ago(30),
        "last_text_question": True,
    }
    rows = [person(1, is_bot=True, **bad), person(2, label="ignore", **bad)]
    lists = select_lists(rows, NOW, S)
    assert lists == WeeklyLists([], [], [])


def test_list_limit_and_order() -> None:
    rows = [person(i, median_gap_days=1.0, last_contact_at=days_ago(15 + i)) for i in range(15)]
    stale = select_lists(rows, NOW, S).stale
    assert len(stale) == 10
    assert ids(stale)[:2] == [14, 13]  # самые давние первыми


def test_render_lines() -> None:
    lists = WeeklyLists(
        stale=[person(1, median_gap_days=5.0, last_contact_at=days_ago(23))],
        dropped=[person(2, msgs_30d=4, msgs_prev90=45)],
        unanswered=[person(3, last_incoming_at=days_ago(3))],
    )
    text = render_weekly(lists, 12, 3, NOW, TEMPLATE, MSK)
    assert "Человек 1 — 23 дн. (обычно раз в 5 дн.)" in text
    assert "Человек 2 — 4 за 30 дн. (было ~15)" in text
    assert "Человек 3 — 3 дн. назад" in text
    assert "открыто 12, просрочено 3" in text


def test_render_escapes_names() -> None:
    lists = WeeklyLists([], [], [person(1, name="<b>Вася</b>", last_incoming_at=days_ago(3))])
    assert "&lt;b&gt;Вася" in render_weekly(lists, 0, 0, NOW, TEMPLATE, MSK)


def test_render_fits_telegram_limit() -> None:
    long = "Очень длинное имя " * 20
    rows = [person(i, name=long, last_incoming_at=days_ago(3)) for i in range(10)]
    text = render_weekly(WeeklyLists(rows, rows, rows), 1, 1, NOW, TEMPLATE, MSK)
    assert len(text) <= 4096


def test_render_empty_week() -> None:
    text = render_weekly(WeeklyLists([], [], []), 0, 0, NOW, TEMPLATE, MSK)
    assert TEMPLATE.empty in text
