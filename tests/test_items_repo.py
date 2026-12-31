from datetime import timedelta

import pytest
from dbhelpers import NOW, chat, episode, item, msg, new_item, rec, sql

from diane.items import ItemAction
from diane.reader.types import ChatKind, ChatMode
from diane.storage.items import ItemsRepo
from diane.storage.processing import ProcessingRepo
from diane.storage.repo import Repo

pytestmark = pytest.mark.db


async def test_get_returns_view(repo: Repo, prepo: ProcessingRepo, irepo: ItemsRepo) -> None:
    await chat(repo, title="Петя")
    i = await item(repo, prepo, 1)
    v = await irepo.get(i)
    assert v is not None
    assert (v.id, v.type, v.text, v.status, v.chat_title) == (
        i,
        "promise_mine",
        "пункт k",
        "open",
        "Петя",
    )
    assert v.suggested_done is False
    assert await irepo.get(i + 1000) is None


async def test_done_writes_feedback_and_closes(
    repo: Repo, prepo: ProcessingRepo, irepo: ItemsRepo
) -> None:
    await chat(repo)
    i = await item(repo, prepo, 1)
    res = await irepo.apply(i, ItemAction.DONE, NOW)
    assert res.changed and not res.conflict
    assert res.view is not None and res.view.status == "done"
    assert await sql(repo, "SELECT status, closed_by FROM items") == [("done", "owner")]
    assert await sql(repo, "SELECT target_type, target_id, kind FROM feedback") == [
        ("item", i, "done")
    ]


async def test_snooze_sets_until(repo: Repo, prepo: ProcessingRepo, irepo: ItemsRepo) -> None:
    await chat(repo)
    i = await item(repo, prepo, 1)
    res = await irepo.apply(i, ItemAction.SNOOZE, NOW, snooze_days=3)
    assert res.view is not None and res.view.snoozed_until == NOW + timedelta(days=3)
    assert await sql(repo, "SELECT kind, snooze_days FROM feedback") == [("snooze", 3)]


async def test_snooze_moves_unsent_reminder(
    repo: Repo, prepo: ProcessingRepo, irepo: ItemsRepo
) -> None:
    """«Отложить» на пункте с ещё не отправленным напоминанием — напоминание сдвигается;
    отправленное не трогаем, у пункта без напоминания оно не появляется."""
    await chat(repo)
    i = await item(repo, prepo, 1, key="a")
    j = await item(repo, prepo, 2, key="b")
    k = await item(repo, prepo, 3, key="c")
    soon = NOW + timedelta(hours=3)
    await sql(
        repo,
        "UPDATE items SET status = 'snoozed', snoozed_until = :t, remind_at = :t WHERE id = :i",
        t=soon,
        i=i,
    )
    await sql(repo, "UPDATE items SET remind_at = :t, reminded_at = :t WHERE id = :i", t=soon, i=j)
    for x in (i, j, k):
        await irepo.apply(x, ItemAction.SNOOZE, NOW, snooze_days=7)
    week = NOW + timedelta(days=7)
    rows = await sql(repo, "SELECT id, snoozed_until, remind_at FROM items ORDER BY id")
    assert rows == [(i, week, week), (j, week, soon), (k, week, None)]


async def test_snooze_requires_known_days(
    repo: Repo, prepo: ProcessingRepo, irepo: ItemsRepo
) -> None:
    await chat(repo)
    i = await item(repo, prepo, 1)
    with pytest.raises(ValueError):
        await irepo.apply(i, ItemAction.SNOOZE, NOW, snooze_days=5)


async def test_wrong_cancels_with_marker(
    repo: Repo, prepo: ProcessingRepo, irepo: ItemsRepo
) -> None:
    await chat(repo)
    i = await item(repo, prepo, 1)
    await irepo.apply(i, ItemAction.WRONG, NOW)
    assert await sql(repo, "SELECT status, closed_by FROM items") == [("cancelled", "wrong")]
    assert await sql(repo, "SELECT kind FROM feedback") == [("wrong",)]


async def test_repeat_action_is_noop(repo: Repo, prepo: ProcessingRepo, irepo: ItemsRepo) -> None:
    await chat(repo)
    i = await item(repo, prepo, 1)
    await irepo.apply(i, ItemAction.DONE, NOW)
    res = await irepo.apply(i, ItemAction.DONE, NOW)
    assert not res.changed
    assert res.view is not None and res.view.status == "done"
    res = await irepo.apply(i, ItemAction.CANCEL, NOW)  # кнопка со старой карточки
    assert not res.changed
    assert await sql(repo, "SELECT count(*) FROM feedback") == [(1,)]
    assert await sql(repo, "SELECT status FROM items") == [("done",)]


async def test_missing_item(irepo: ItemsRepo) -> None:
    res = await irepo.apply(424242, ItemAction.DONE, NOW)
    assert res.view is None and not res.changed


async def test_undo_reopens(repo: Repo, prepo: ProcessingRepo, irepo: ItemsRepo) -> None:
    await chat(repo)
    i = await item(repo, prepo, 1)
    await irepo.apply(i, ItemAction.SNOOZE, NOW, snooze_days=1)
    res = await irepo.apply(i, ItemAction.UNDO, NOW)
    assert res.changed
    assert await sql(repo, "SELECT status, closed_at, closed_by, snoozed_until FROM items") == [
        ("open", None, None, None)
    ]
    assert await sql(repo, "SELECT kind FROM feedback ORDER BY id") == [("snooze",), ("undo",)]


async def test_undo_conflict_keeps_status(
    repo: Repo, prepo: ProcessingRepo, irepo: ItemsRepo
) -> None:
    await chat(repo)
    a = await item(repo, prepo, 1, key="same")
    await irepo.apply(a, ItemAction.DONE, NOW)
    await item(repo, prepo, 2, key="same")  # модель снова нашла то же — новый открытый
    res = await irepo.apply(a, ItemAction.UNDO, NOW)
    assert res.conflict and not res.changed
    assert res.view is not None and res.view.status == "done"
    assert await sql(repo, "SELECT kind FROM feedback ORDER BY id") == [("done",)]


async def test_wake_snoozed(repo: Repo, prepo: ProcessingRepo, irepo: ItemsRepo) -> None:
    await chat(repo)
    a = await item(repo, prepo, 1, key="a")
    b = await item(repo, prepo, 2, key="b")
    await irepo.apply(a, ItemAction.SNOOZE, NOW - timedelta(days=2), snooze_days=1)
    await irepo.apply(b, ItemAction.SNOOZE, NOW, snooze_days=3)
    assert await irepo.wake_snoozed(NOW) == 1
    rows = await sql(repo, "SELECT id, status, snoozed_until IS NOT NULL FROM items ORDER BY id")
    assert rows == [(a, "open", True), (b, "snoozed", True)]


async def test_snoozed_blocks_duplicate_from_analysis(
    repo: Repo, prepo: ProcessingRepo, irepo: ItemsRepo
) -> None:
    await chat(repo)
    a = await item(repo, prepo, 1, key="same")
    await irepo.apply(a, ItemAction.SNOOZE, NOW, snooze_days=7)
    ep = await episode(repo, prepo, 2, NOW - timedelta(hours=2))
    assert await prepo.save_analysis(ep, rec(), [new_item("same")], [], [], 1) == (0, 1)
    assert await sql(repo, "SELECT count(*) FROM items") == [(1,)]


async def test_snoozed_items_in_episode_context(
    repo: Repo, prepo: ProcessingRepo, irepo: ItemsRepo
) -> None:
    await chat(repo)
    a = await item(repo, prepo, 1, key="same", end_at=NOW - timedelta(days=1))
    await irepo.apply(a, ItemAction.SNOOZE, NOW, snooze_days=7)
    ep = await episode(repo, prepo, 2, NOW - timedelta(hours=2))
    ctx = await prepo.load_episode(ep)
    assert [o.id for o in ctx.open_items] == [a]


async def test_page_order_and_total(repo: Repo, prepo: ProcessingRepo, irepo: ItemsRepo) -> None:
    from datetime import date

    await chat(repo)
    late = await item(repo, prepo, 1, key="late", due=date(2026, 12, 1))
    soon = await item(repo, prepo, 2, key="soon", due=date(2026, 11, 20))
    nodue = await item(repo, prepo, 3, key="nodue")
    other = await item(repo, prepo, 4, key="q", type_="question_to_me")
    done = await item(repo, prepo, 5, key="done")
    await irepo.apply(done, ItemAction.DONE, NOW)
    views, total = await irepo.page(["promise_mine"], 0, 2)
    assert total == 3
    assert [v.id for v in views] == [soon, late]
    views, _ = await irepo.page(["promise_mine"], 2, 2)
    assert [v.id for v in views] == [nodue]
    views, total = await irepo.page(["question_to_me"], 0, 10)
    assert ([v.id for v in views], total) == ([other], 1)


async def test_chats_sorted_by_activity_and_filtered(repo: Repo, irepo: ItemsRepo) -> None:
    await chat(repo, -1, title="Работа")
    await chat(repo, -2, title="Семья")
    await repo.sync_client_chats({-2})
    await chat(repo, -3, kind=ChatKind.CHANNEL, title="Канал работа")
    await msg(repo, 1, NOW - timedelta(days=1), chat_id=-1)
    for n in range(2, 5):
        await msg(repo, n, NOW - timedelta(days=1), chat_id=-2)
    await msg(repo, 9, NOW - timedelta(days=20), chat_id=-1)  # старое — не считаем
    views, total = await irepo.chats(None, NOW - timedelta(days=7), 0, 10)
    assert total == 2
    assert [(v.id, v.messages_7d, v.is_client) for v in views] == [(-2, 3, True), (-1, 1, False)]
    views, total = await irepo.chats("рабо", NOW - timedelta(days=7), 0, 10)
    assert ([v.id for v in views], total) == ([-1], 1)


async def test_set_chat_mode_manual(repo: Repo, irepo: ItemsRepo) -> None:
    await chat(repo, -1, title="Группа")
    await chat(repo, 5, kind=ChatKind.PRIVATE, title="Петя")
    await repo.sync_client_chats({-1})
    v = await irepo.set_chat_mode(-1, "mentions")
    assert v is not None and v.mode == "mentions" and v.is_client
    assert await sql(repo, "SELECT mode, mode_manual FROM chats WHERE id = -1") == [
        ("mentions", True)
    ]
    with pytest.raises(ValueError):
        await irepo.set_chat_mode(5, "mentions")
    with pytest.raises(ValueError):
        await irepo.set_chat_mode(-1, "loud")
    assert await irepo.set_chat_mode(777, "off") is None
    assert ChatMode.OFF.value == "off"


async def test_chat_view(repo: Repo, irepo: ItemsRepo) -> None:
    await chat(repo, -1, title="Работа")
    await repo.sync_client_chats({-1})
    await msg(repo, 1, NOW - timedelta(days=1), chat_id=-1)
    await msg(repo, 2, NOW - timedelta(days=30), chat_id=-1)
    v = await irepo.chat(-1, NOW - timedelta(days=7))
    assert v is not None and (v.title, v.mode, v.messages_7d) == ("Работа", "full", 1)
    assert v.is_client
    assert await irepo.chat(-999, NOW) is None


async def test_modes_changed_since(repo: Repo, irepo: ItemsRepo) -> None:
    await chat(repo, -1, title="А")
    await chat(repo, -2, title="Б")
    rows = await sql(repo, "SELECT now()")
    before = rows[0][0]
    await irepo.set_chat_mode(-1, "off")
    changed = await repo.modes_changed_since(before - timedelta(seconds=1))  # type: ignore[operator]
    assert changed == {-1: ChatMode.OFF}


async def test_hint_counts(repo: Repo, prepo: ProcessingRepo, irepo: ItemsRepo) -> None:
    from diane.storage.items import hint_counts

    await chat(repo)
    ids = [await item(repo, prepo, n, key=f"k{n}") for n in range(1, 7)]
    ep = await episode(repo, prepo, 50, NOW - timedelta(hours=2))
    await prepo.save_analysis(ep, rec(), [], [], ids[:5], 1)  # подсказка у первых пяти
    await irepo.apply(ids[0], ItemAction.DONE, NOW)
    await irepo.apply(ids[1], ItemAction.DONE, NOW)
    await irepo.apply(ids[2], ItemAction.SNOOZE, NOW, snooze_days=1)
    await irepo.apply(ids[3], ItemAction.WRONG, NOW)
    await irepo.apply(ids[5], ItemAction.DONE, NOW)  # без подсказки
    # Старый процесс ещё мог закрыть пункт после применения миграции.
    await sql(repo, "UPDATE items SET closed_by = 'sam' WHERE id = :i", i=ids[5])
    async with repo._sf() as s:  # noqa: SLF001
        counts = await hint_counts(s)
    assert counts == {
        "confirmed": 2,
        "snoozed": 1,
        "cancelled": 1,
        "untouched": 1,
        "done_without_hint": 1,
    }
    stats = await prepo.stats()
    assert stats["done_hints"] == counts


async def test_view_has_conversation_date(
    repo: Repo, prepo: ProcessingRepo, irepo: ItemsRepo
) -> None:
    await chat(repo)
    i = await item(repo, prepo, 1, end_at=NOW - timedelta(days=20))
    v = await irepo.get(i)
    assert v is not None and v.seen_at == NOW - timedelta(days=20)
    res = await irepo.apply(i, ItemAction.DONE, NOW)
    assert res.view is not None and res.view.seen_at == NOW - timedelta(days=20)
    views, _ = await irepo.page(["promise_mine"], 0, 10)
    assert views == []  # закрыт


async def test_undo_clears_unsent_reminder(
    repo: Repo, prepo: ProcessingRepo, irepo: ItemsRepo
) -> None:
    """«Вернуть» отложенный пункт — Алекс открыл его сам: неотправленное напоминание не нужно;
    отправленное (reminded_at) остаётся как было."""
    await chat(repo)
    i = await item(repo, prepo, 1, key="a")
    j = await item(repo, prepo, 2, key="b")
    soon = NOW + timedelta(hours=3)
    for x in (i, j):
        await sql(
            repo,
            "UPDATE items SET status = 'snoozed', snoozed_until = :t, remind_at = :t WHERE id = :i",
            t=soon,
            i=x,
        )
    await sql(repo, "UPDATE items SET reminded_at = :t WHERE id = :i", t=NOW, i=j)
    for x in (i, j):
        await irepo.apply(x, ItemAction.UNDO, NOW)
    rows = await sql(repo, "SELECT id, status, remind_at, reminded_at FROM items ORDER BY id")
    assert rows == [(i, "open", None, None), (j, "open", soon, NOW)]


@pytest.mark.parametrize("block", ["none", "undo", "snooze", "later", "disabled", "another"])
async def test_auto_delivery(
    repo: Repo, prepo: ProcessingRepo, irepo: ItemsRepo, block: str
) -> None:
    from diane.storage.items import hint_counts

    await chat(repo, kind=ChatKind.PRIVATE)
    i = await item(repo, prepo, 1, type_="request_to_me")
    await sql(repo, "UPDATE items SET source_message_id=1,text='Прислать договор'")
    await sql(repo, "UPDATE messages SET text='Пришлёшь договор?'")
    if block == "undo":
        await irepo.apply(i, ItemAction.DONE, NOW)
        await irepo.apply(i, ItemAction.UNDO, NOW)
    if block == "snooze":
        await irepo.apply(i, ItemAction.SNOOZE, NOW, 1)
    ep = await episode(repo, prepo, 2, NOW - timedelta(hours=2))
    await sql(
        repo,
        "UPDATE messages SET text='Отправил договор.',reply_to=1,is_outgoing=true "
        "WHERE message_id=2",
    )
    if block == "later":
        await msg(repo, 3, NOW - timedelta(hours=1), text_="Не пришло")
    if block == "another":
        await sql(repo, "UPDATE messages SET reply_to=null WHERE message_id=2")
    await prepo.save_analysis(ep, rec(), [], [], [i], 1, auto_close=block != "disabled")
    v = await irepo.get(i)
    assert v and v.suggested_done
    if block != "none":
        assert v.status in ("open", "snoozed")
        return
    assert (v.status, v.closed_by) == ("done", "auto")
    async with repo._sf() as s:  # noqa: SLF001
        assert (await hint_counts(s))["confirmed"] == 0
    assert await sql(repo, "select count(*) from feedback") == [(0,)]
    assert (await irepo.apply(i, ItemAction.UNDO, NOW)).changed


async def test_auto_time_answer(repo: Repo, prepo: ProcessingRepo, irepo: ItemsRepo) -> None:
    await chat(repo, kind=ChatKind.PRIVATE)
    i = await item(repo, prepo, 1, type_="question_to_me")
    await sql(repo, "UPDATE items SET source_message_id=1,text='Во сколько созвон?'")
    await sql(repo, "UPDATE messages SET text='Во сколько созвон?'")
    ep = await episode(repo, prepo, 2, NOW - timedelta(hours=2))
    await sql(
        repo, "UPDATE messages SET text='В 17:00', reply_to=1, is_outgoing=true WHERE message_id=2"
    )
    await prepo.save_analysis(ep, rec(), [], [], [i], 1, auto_close=True)
    view = await irepo.get(i)
    assert view and view.status == "done" and view.closed_by == "auto"
