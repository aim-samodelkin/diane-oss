from datetime import timedelta

import pytest
from dbhelpers import NOW, chat, episode, new_item, rec, sql

from diane.storage.alerts import AlertsRepo, Candidate
from diane.storage.processing import ProcessingRepo
from diane.storage.repo import Repo

pytestmark = pytest.mark.db

HOUR = timedelta(hours=1)
# эпизод закрыт, когда тишина дольше часа: свежий эпизод — 2 ч назад
FRESH = 2 * HOUR


async def _analyzed(
    repo: Repo,
    prepo: ProcessingRepo,
    message_id: int,
    ago: timedelta,
    importance: int = 3,
    items: list[tuple[str, str]] | None = None,
    seen: list[int] | None = None,
) -> int:
    ep = await episode(repo, prepo, message_id, NOW - ago)
    news = [new_item(k, t) for k, t in items or []]
    await prepo.save_analysis(ep, rec(importance, summary="сводка"), news, seen or [], [], 1)
    return ep


async def _item_ids(repo: Repo, ep: int) -> list[int]:
    rows = await sql(repo, "SELECT id FROM items WHERE episode_id = :e ORDER BY id", e=ep)
    return [int(r[0]) for r in rows]  # type: ignore[call-overload]


async def test_fresh_candidates_skip_old_and_existing(
    repo: Repo, prepo: ProcessingRepo, arepo: AlertsRepo
) -> None:
    await chat(repo)
    fresh = await _analyzed(repo, prepo, 1, FRESH)
    await _analyzed(repo, prepo, 2, 5 * HOUR)  # из истории или после простоя
    await _analyzed(repo, prepo, 3, FRESH + timedelta(minutes=5), importance=2)
    failed = await episode(repo, prepo, 4, NOW - HOUR)
    await prepo.mark_episode(failed, "failed", attempt=True)
    signaled = await _analyzed(repo, prepo, 5, FRESH + timedelta(minutes=10))
    await arepo.create(Candidate(signaled, -1001, NOW - HOUR, []), [], "sent")

    got = await arepo.fresh_candidates(NOW - 3 * HOUR, 3)

    assert [c.episode_id for c in got] == [fresh]
    assert got[0].chat_id == -1001
    assert got[0].items == []


async def test_candidate_items_include_reseen(
    repo: Repo, prepo: ProcessingRepo, arepo: AlertsRepo
) -> None:
    await chat(repo)
    old = await _analyzed(repo, prepo, 1, 30 * HOUR, importance=1, items=[("a", "promise_mine")])
    (reseen,) = await _item_ids(repo, old)
    closed_ep = await _analyzed(repo, prepo, 2, 29 * HOUR, importance=1, items=[("b", "decision")])
    (closed,) = await _item_ids(repo, closed_ep)
    await sql(repo, "UPDATE items SET status = 'done' WHERE id = :i", i=closed)
    ep = await _analyzed(
        repo, prepo, 3, FRESH, items=[("c", "request_to_me")], seen=[reseen, closed]
    )
    (own,) = await _item_ids(repo, ep)

    (c,) = await arepo.fresh_candidates(NOW - 3 * HOUR, 3)

    assert c.episode_id == ep
    assert sorted(c.items) == sorted(
        [(own, "request_to_me", True), (reseen, "promise_mine", False)]
    )


async def test_create_is_unique_by_episode(
    repo: Repo, prepo: ProcessingRepo, arepo: AlertsRepo
) -> None:
    await chat(repo)
    ep = await _analyzed(repo, prepo, 1, FRESH)
    c = Candidate(ep, -1001, NOW - HOUR, [])
    first = await arepo.create(c, [], "pending")
    assert first is not None
    assert await arepo.create(c, [], "pending") is None
    assert await sql(repo, "SELECT count(*) FROM alerts") == [(1,)]


async def test_pending_sent_since_and_counts(
    repo: Repo, prepo: ProcessingRepo, arepo: AlertsRepo
) -> None:
    await chat(repo)
    a = await _analyzed(repo, prepo, 1, 2.5 * HOUR)
    b = await _analyzed(repo, prepo, 2, FRESH)
    c = await _analyzed(repo, prepo, 3, 3 * HOUR)
    ida = await arepo.create(Candidate(a, -1001, NOW - 2 * HOUR, []), [], "pending")
    idb = await arepo.create(Candidate(b, -1001, NOW - HOUR, []), [], "pending")
    await arepo.create(Candidate(c, -1001, NOW - 3 * HOUR, []), [], "duplicate")
    assert ida is not None and idb is not None

    pending = await arepo.pending()
    assert [p.id for p in pending] == [ida, idb]  # по времени эпизода
    assert pending[0].attempts == 0
    await arepo.set_items(ida, [5, 6])
    assert await sql(repo, "SELECT item_ids FROM alerts WHERE id = :i", i=ida) == [([5, 6],)]

    assert await arepo.send_failed(ida) == 1
    assert await arepo.send_failed(ida) == 2
    await arepo.mark_sent(idb, 777, NOW)
    await arepo.set_status(ida, "over_limit")

    assert await arepo.pending() == []
    assert await arepo.sent_since(NOW - HOUR) == 1
    assert await arepo.sent_since(NOW + HOUR) == 0
    assert await sql(repo, "SELECT message_id FROM alerts WHERE id = :i", i=idb) == [(777,)]


async def test_signaled_item_ids_only_pending_and_sent(
    repo: Repo, prepo: ProcessingRepo, arepo: AlertsRepo
) -> None:
    await chat(repo)
    eps = [await _analyzed(repo, prepo, n, HOUR * n) for n in (1, 2, 3)]
    await arepo.create(Candidate(eps[0], -1001, NOW, []), [10, 11], "sent")
    await arepo.create(Candidate(eps[1], -1001, NOW, []), [12], "pending")
    await arepo.create(Candidate(eps[2], -1001, NOW, []), [13], "over_limit")
    assert await arepo.signaled_item_ids() == {10, 11, 12}


async def test_view_keeps_item_order_and_status(
    repo: Repo, prepo: ProcessingRepo, arepo: AlertsRepo
) -> None:
    await chat(repo, title="Петя")
    ep = await _analyzed(
        repo, prepo, 1, FRESH, items=[("a", "promise_mine"), ("b", "question_to_me")]
    )
    first, second = await _item_ids(repo, ep)
    await sql(repo, "UPDATE items SET status = 'done' WHERE id = :i", i=first)
    alert = await arepo.create(Candidate(ep, -1001, NOW - HOUR, []), [second, first], "pending")
    assert alert is not None

    v = await arepo.view(alert)

    assert v is not None
    assert (v.alert_id, v.chat_title, v.summary, v.reason) == (alert, "Петя", "сводка", "потому")
    assert v.end_at == NOW - HOUR  # из сигнала, не из эпизода
    assert [(i.id, i.status) for i in v.items] == [(second, "open"), (first, "done")]
    assert v.reaction is None
    assert await arepo.view(alert + 100) is None


async def test_react_writes_feedback_once(
    repo: Repo, prepo: ProcessingRepo, arepo: AlertsRepo
) -> None:
    await chat(repo)
    ep = await _analyzed(repo, prepo, 1, FRESH)
    alert = await arepo.create(Candidate(ep, -1001, NOW - HOUR, []), [], "sent")
    assert alert is not None

    v, changed = await arepo.react(alert, "not_important", NOW)
    assert changed and v is not None and v.reaction == "not_important"
    _, again = await arepo.react(alert, "not_important", NOW)
    assert not again
    v, changed = await arepo.react(alert, "important", NOW)
    assert changed and v is not None and v.reaction == "important"

    rows = await sql(repo, "SELECT target_type, target_id, kind FROM feedback ORDER BY id")
    assert rows == [("alert", alert, "not_important"), ("alert", alert, "important")]
    assert await arepo.react(alert + 100, "important", NOW) == (None, False)
    with pytest.raises(ValueError):
        await arepo.react(alert, "meh", NOW)
