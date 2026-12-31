from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from dbhelpers import NOW, chat, episode, item, rec, sql

from diane.items import ItemAction
from diane.storage.items import ItemsRepo
from diane.storage.processing import ProcessingRepo
from diane.storage.repo import Repo
from diane.storage.reports import ReportsRepo

pytestmark = pytest.mark.db

START = NOW - timedelta(hours=24)
END = NOW
LOOKBACK = START - timedelta(hours=48)


async def _created(repo: Repo, item_id: int, at: datetime) -> None:
    await sql(repo, "UPDATE items SET created_at = :t WHERE id = :i", t=at, i=item_id)


async def _analyzed(
    repo: Repo, prepo: ProcessingRepo, mid: int, end_at: object, importance: int, summary: str
) -> int:
    ep = await episode(repo, prepo, mid, end_at)  # type: ignore[arg-type]
    await prepo.save_analysis(ep, rec(importance, summary), [], [], [], 1)
    return ep


async def test_episodes_window_and_lookback(
    repo: Repo, prepo: ProcessingRepo, rrepo: ReportsRepo
) -> None:
    await chat(repo, title="Петя")
    a = await _analyzed(repo, prepo, 1, NOW - timedelta(hours=5), 2, "a")
    b = await _analyzed(repo, prepo, 2, NOW - timedelta(hours=4), 3, "b")
    await _analyzed(repo, prepo, 3, NOW - timedelta(hours=3), 0, "нулевая")
    old = await _analyzed(repo, prepo, 4, NOW - timedelta(days=10), 3, "старая история")
    late = await _analyzed(repo, prepo, 5, NOW - timedelta(hours=6), 2, "после окна")
    await sql(repo, "UPDATE episodes SET analyzed_at = :t", t=NOW - timedelta(hours=1))
    await sql(repo, "UPDATE episodes SET analyzed_at = :t WHERE id = :e", t=NOW, e=late)
    eps = await rrepo.episodes(START, END, LOOKBACK, min_importance=1, limit=10)
    assert [e.id for e in eps] == [b, a]
    assert eps[0].chat_title == "Петя" and eps[0].summary == "b"
    assert old not in [e.id for e in eps]
    assert len(await rrepo.episodes(START, END, LOOKBACK, min_importance=1, limit=1)) == 1


async def test_new_items_window(repo: Repo, prepo: ProcessingRepo, rrepo: ReportsRepo) -> None:
    await chat(repo)
    a = await item(repo, prepo, 1, key="a")
    b = await item(repo, prepo, 2, key="b", type_="promise_theirs")
    c = await item(repo, prepo, 3, key="c")
    await sql(repo, "UPDATE items SET created_at = :t", t=NOW - timedelta(hours=2))
    await _created(repo, c, NOW - timedelta(days=2))
    got = await rrepo.new_items(START, END, LOOKBACK)
    assert [v.id for v in got] == [a]
    assert await sql(repo, "select status from items where id=:key", key=b) == [("archived",)]
    await sql(repo, "update items set status='open' where id=:key", key=b)
    got = await rrepo.new_items(START, END, LOOKBACK)
    assert [v.id for v in got] == [a, b]
    assert all(v.seen_at == NOW - timedelta(hours=3) for v in got)


async def test_new_items_skip_closed(
    repo: Repo, prepo: ProcessingRepo, rrepo: ReportsRepo, irepo: ItemsRepo
) -> None:
    await chat(repo)
    a = await item(repo, prepo, 1, key="a")
    await sql(repo, "UPDATE items SET created_at = :t", t=NOW - timedelta(hours=2))
    await irepo.apply(a, ItemAction.DONE, NOW)
    assert await rrepo.new_items(START, END, LOOKBACK) == []


async def test_stale_reasons_and_no_double(
    repo: Repo, prepo: ProcessingRepo, rrepo: ReportsRepo, irepo: ItemsRepo
) -> None:
    await chat(repo)
    overdue = await item(repo, prepo, 1, key="o", due=date(2026, 11, 10))
    woke = await item(repo, prepo, 2, key="w")
    hint = await item(repo, prepo, 3, key="h", due=date(2026, 11, 1))  # и просрочен, и подсказка
    fresh = await item(repo, prepo, 4, key="f", due=date(2026, 11, 1))  # создан в окне
    await item(repo, prepo, 5, key="ok")
    await sql(repo, "UPDATE items SET created_at = :t", t=NOW - timedelta(days=5))
    await _created(repo, fresh, NOW - timedelta(hours=1))
    await irepo.apply(woke, ItemAction.SNOOZE, NOW - timedelta(days=2), snooze_days=1)
    await irepo.wake_snoozed(NOW)
    ep = await episode(repo, prepo, 9, NOW - timedelta(hours=5))
    await prepo.save_analysis(ep, rec(), [], [], [hint], 1)
    got = await rrepo.stale_items(date(2026, 11, 14), START, END, limit=10)
    assert [(s.item.id, s.reason) for s in got] == [
        (overdue, "overdue"),
        (hint, "overdue"),
        (woke, "woke"),
    ]
    assert len(await rrepo.stale_items(date(2026, 11, 14), START, END, limit=2)) == 2


async def test_done_hint_reason(repo: Repo, prepo: ProcessingRepo, rrepo: ReportsRepo) -> None:
    await chat(repo)
    hint = await item(repo, prepo, 1, key="h")
    await sql(repo, "UPDATE items SET created_at = :t", t=NOW - timedelta(days=5))
    ep = await episode(repo, prepo, 9, NOW - timedelta(hours=5))
    await prepo.save_analysis(ep, rec(), [], [], [hint], 1)
    got = await rrepo.stale_items(date(2026, 11, 14), START, END, limit=10)
    assert [(s.item.id, s.reason, s.item.suggested_done) for s in got] == [
        (hint, "done_hint", True)
    ]


async def test_open_count(repo: Repo, prepo: ProcessingRepo, rrepo: ReportsRepo) -> None:
    await chat(repo)
    await item(repo, prepo, 1, key="a")
    await item(repo, prepo, 2, key="b")
    assert await rrepo.open_count() == 2


async def test_save_last_end_and_unsent(repo: Repo, rrepo: ReportsRepo) -> None:
    assert await rrepo.last_end() is None
    r1 = await rrepo.save("daily", START, END, "текст", [1, 2], "m", Decimal("0.001"))
    await rrepo.save("today", END, END + timedelta(hours=1), "т", [], None, Decimal(0))
    assert await rrepo.last_end() == END
    unsent = await rrepo.unsent(NOW - timedelta(hours=1), max_attempts=3)
    assert [u.id for u in unsent] == [r1]
    assert unsent[0].text == "текст" and unsent[0].item_ids == [1, 2]
    await rrepo.bump_attempt(r1, NOW)
    got = await rrepo.unsent(NOW - timedelta(hours=1), max_attempts=3)
    assert (got[0].attempts, got[0].last_attempt_at) == (1, NOW)
    await rrepo.bump_attempt(r1, NOW)
    await rrepo.bump_attempt(r1, NOW)
    assert await rrepo.unsent(NOW - timedelta(hours=1), max_attempts=3) == []
    await rrepo.mark_sent(r1, 555)
    q = "SELECT message_id, sent_at IS NOT NULL FROM daily_reports WHERE id = :i"
    assert await sql(repo, q, i=r1) == [(555, True)]


async def test_unsent_includes_weekly(repo: Repo, rrepo: ReportsRepo) -> None:
    w = await rrepo.save("weekly", START, END, "сводка", [], None, Decimal(0))
    await rrepo.save("today", START, END, "т", [], None, Decimal(0))
    unsent = await rrepo.unsent(NOW - timedelta(hours=1), max_attempts=3)
    assert [(u.id, u.kind) for u in unsent] == [(w, "weekly")]
