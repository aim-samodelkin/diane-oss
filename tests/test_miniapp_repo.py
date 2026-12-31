from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from dbhelpers import NOW, chat, msg, new_item, rec, sql

from diane.people.stats import Msg, compute
from diane.processing.types import Segment
from diane.reader.types import ChatKind, PersonInfo
from diane.storage.miniapp import MiniAppRepo
from diane.storage.people import PeopleRepo
from diane.storage.processing import ProcessingRepo
from diane.storage.repo import Repo

pytestmark = pytest.mark.db

GAP = timedelta(minutes=60)
CHAT = -1001234567890


async def _episode(repo: Repo, prepo: ProcessingRepo, chat_id: int, ids: list[int]) -> int:
    refs = [r for r in await prepo.unassigned_messages(chat_id) if r.message_id in ids]
    await prepo.apply_segments(chat_id, [Segment(None, None, refs)], NOW, GAP)
    rows = await sql(
        repo,
        "SELECT episode_id FROM messages WHERE chat_id=:c AND message_id=:m",
        c=chat_id,
        m=ids[0],
    )
    return int(rows[0][0])  # type: ignore[call-overload]


async def _item(
    repo: Repo, prepo: ProcessingRepo, ep: int, source: int | None, person: int | None = None
) -> int:
    it = new_item("k", "request_to_me")
    it = type(it)(**{**it.__dict__, "source_message_id": source, "person_id": person})
    await prepo.save_analysis(ep, rec(summary="обсудили смету"), [it], [], [], 3)
    rows = await sql(repo, "SELECT id FROM items WHERE episode_id = :e", e=ep)
    return int(rows[0][0])  # type: ignore[call-overload]


async def _setup(
    repo: Repo, prepo: ProcessingRepo, kind: ChatKind = ChatKind.SUPERGROUP, chat_id: int = CHAT
) -> int:
    await chat(repo, chat_id=chat_id, kind=kind, title="Проект")
    await repo.upsert_person(PersonInfo(10, "Иван", "Петров", "ivan", False))
    t = NOW - timedelta(hours=5)
    await msg(repo, 1, t, chat_id=chat_id, text_="привет", sender_id=10)
    await msg(
        repo, 2, t + timedelta(minutes=1), chat_id=chat_id, text_="обсудим смету?", sender_id=10
    )
    await msg(
        repo,
        3,
        t + timedelta(minutes=2),
        chat_id=chat_id,
        text_="давай завтра",
        sender_id=1,
        outgoing=True,
    )
    return await _episode(repo, prepo, chat_id, [1, 2, 3])


async def test_detail_has_episode_messages_and_source(
    repo: Repo, prepo: ProcessingRepo, mrepo: MiniAppRepo
) -> None:
    ep = await _setup(repo, prepo)
    i = await _item(repo, prepo, ep, source=2, person=10)
    d = await mrepo.item_detail(i)
    assert d is not None
    assert d.item.id == i and d.item.type == "request_to_me" and d.item.chat_title == "Проект"
    assert d.chat_kind == "supergroup"
    assert d.person_name == "Иван Петров"
    assert d.source_message_id == 2
    assert d.episode.summary == "обсудили смету" and d.episode.importance_reason == "потому"
    assert [m.message_id for m in d.episode.messages] == [1, 2, 3]
    first, _, last = d.episode.messages
    assert first.sender_name == "Иван Петров" and first.outgoing is False
    assert last.sender_name is None and last.outgoing is True and last.text == "давай завтра"
    assert d.link == "https://t.me/c/1234567890/2"
    assert d.done_episode is None


async def test_detail_without_source(repo: Repo, prepo: ProcessingRepo, mrepo: MiniAppRepo) -> None:
    ep = await _setup(repo, prepo)
    i = await _item(repo, prepo, ep, source=None)
    d = await mrepo.item_detail(i)
    assert d is not None
    assert d.source_message_id is None and d.person_name is None
    assert len(d.episode.messages) == 3
    assert d.link == "https://t.me/c/1234567890/1"  # первое сообщение эпизода


async def test_detail_done_episode(repo: Repo, prepo: ProcessingRepo, mrepo: MiniAppRepo) -> None:
    ep = await _setup(repo, prepo)
    i = await _item(repo, prepo, ep, source=2)
    await msg(
        repo,
        4,
        NOW - timedelta(hours=1),
        chat_id=CHAT,
        text_="отправил",
        sender_id=1,
        outgoing=True,
    )
    done_ep = await _episode(repo, prepo, CHAT, [4])
    await sql(repo, "UPDATE episodes SET status = 'closed' WHERE id = :e", e=done_ep)
    await prepo.save_analysis(done_ep, rec(summary="Алекс отправил смету"), [], [], [i], 1)
    d = await mrepo.item_detail(i)
    assert d is not None and d.item.suggested_done is True
    assert d.done_episode is not None
    assert d.done_episode.summary == "Алекс отправил смету"
    assert [m.text for m in d.done_episode.messages] == ["отправил"]


async def test_detail_link_private_uses_person_username(
    repo: Repo, prepo: ProcessingRepo, mrepo: MiniAppRepo
) -> None:
    ep = await _setup(repo, prepo, kind=ChatKind.PRIVATE, chat_id=10)
    i = await _item(repo, prepo, ep, source=2)
    d = await mrepo.item_detail(i)
    assert d is not None and d.link == "https://t.me/ivan"


async def test_detail_missing(mrepo: MiniAppRepo) -> None:
    assert await mrepo.item_detail(999) is None


async def _many(repo: Repo, n: int = 100, chat_id: int = CHAT) -> None:
    await chat(repo, chat_id=chat_id, kind=ChatKind.SUPERGROUP)
    for k in range(1, n + 1):
        await msg(repo, k, NOW - timedelta(minutes=n - k), chat_id=chat_id, text_=f"m{k}")


async def test_messages_before_after_around(repo: Repo, mrepo: MiniAppRepo) -> None:
    await _many(repo)
    before = await mrepo.messages(CHAT, 50, "before", 30)
    assert [m.message_id for m in before] == list(range(20, 50))
    after = await mrepo.messages(CHAT, 50, "after", 30)
    assert [m.message_id for m in after] == list(range(51, 81))
    around = await mrepo.messages(CHAT, 50, "around", 30)
    assert [m.message_id for m in around] == list(range(35, 65))


async def test_messages_latest_without_anchor(repo: Repo, mrepo: MiniAppRepo) -> None:
    await _many(repo)
    latest = await mrepo.messages(CHAT, None, "before", 30)
    assert [m.message_id for m in latest] == list(range(71, 101))


async def test_messages_unknown_anchor_is_empty(repo: Repo, mrepo: MiniAppRepo) -> None:
    await _many(repo, 5)
    assert await mrepo.messages(CHAT, 999, "around", 30) == []


async def test_messages_other_chat_not_mixed(repo: Repo, mrepo: MiniAppRepo) -> None:
    await _many(repo, 10)
    await _many(repo, 10, chat_id=-1009)
    got = await mrepo.messages(CHAT, None, "before", 100)
    assert {m.chat_id for m in got} == {CHAT} and len(got) == 10


async def _items(repo: Repo, prepo: ProcessingRepo) -> dict[str, int]:
    """Пункты разных типов в двух чатах. Ключ — dedup_key."""
    from dbhelpers import item

    await chat(repo, chat_id=-1001, title="А")
    await chat(repo, chat_id=-1002, title="Б")
    ids = {
        "mine": await item(repo, prepo, 1, "mine", "promise_mine", chat_id=-1001),
        "theirs": await item(repo, prepo, 2, "theirs", "promise_theirs", chat_id=-1001),
        "req": await item(repo, prepo, 3, "req", "request_to_me", chat_id=-1002),
        "q": await item(repo, prepo, 4, "q", "question_to_me", chat_id=-1002),
    }
    # Владелец вернул чужое обещание из архива, в выборке все четыре типа.
    await sql(repo, "UPDATE items SET status='open' WHERE id=:key", key=ids["theirs"])
    return ids


async def test_items_tab_types(repo: Repo, prepo: ProcessingRepo, mrepo: MiniAppRepo) -> None:
    ids = await _items(repo, prepo)
    views, total = await mrepo.items(["request_to_me", "question_to_me"], False, None, 0, 30)
    assert {v.id for v in views} == {ids["req"], ids["q"]} and total == 2
    all_views, all_total = await mrepo.items(None, False, None, 0, 30)
    assert all_total == 4 and all(v.seen_at is not None for v in all_views)


async def test_items_chat_filter(repo: Repo, prepo: ProcessingRepo, mrepo: MiniAppRepo) -> None:
    ids = await _items(repo, prepo)
    views, total = await mrepo.items(None, False, -1001, 0, 30)
    assert {v.id for v in views} == {ids["mine"], ids["theirs"]} and total == 2


async def test_items_closed_newest_first(
    repo: Repo, prepo: ProcessingRepo, mrepo: MiniAppRepo
) -> None:
    ids = await _items(repo, prepo)
    await sql(
        repo,
        "UPDATE items SET status='done', closed_at=:t WHERE id=:i",
        t=NOW - timedelta(days=2),
        i=ids["mine"],
    )
    await sql(
        repo,
        "UPDATE items SET status='cancelled', closed_at=:t WHERE id=:i",
        t=NOW - timedelta(days=1),
        i=ids["req"],
    )
    views, total = await mrepo.items(None, True, None, 0, 30)
    assert [v.id for v in views] == [ids["req"], ids["mine"]] and total == 2
    open_views, open_total = await mrepo.items(None, False, None, 0, 30)
    assert open_total == 2


async def test_items_paging(repo: Repo, prepo: ProcessingRepo, mrepo: MiniAppRepo) -> None:
    await _items(repo, prepo)
    first, total = await mrepo.items(None, False, None, 0, 3)
    rest, _ = await mrepo.items(None, False, None, 3, 3)
    assert total == 4 and len(first) == 3 and len(rest) == 1
    assert not {v.id for v in first} & {v.id for v in rest}


async def test_items_person_filter(repo: Repo, prepo: ProcessingRepo, mrepo: MiniAppRepo) -> None:
    """Пункты с человеком: из его личного чата и те, где он участник в группе."""
    from dbhelpers import item

    ids = await _items(repo, prepo)
    await chat(repo, chat_id=10, title="Иван", kind=ChatKind.PRIVATE)
    own = await item(repo, prepo, 5, "own", "promise_mine", chat_id=10)
    await sql(repo, "UPDATE items SET person_id = 10 WHERE id = :i", i=ids["req"])
    views, total = await mrepo.items(None, False, None, 0, 30, person_id=10)
    assert {v.id for v in views} == {own, ids["req"]} and total == 2
    # в списке людей у Ивана тот же счёт: личный чат и пункт в группе
    await repo.upsert_person(PersonInfo(10, "Иван", None, None, False))
    await msg(repo, 9, NOW, chat_id=10, sender_id=10)
    ivan = await mrepo.person(10, NOW)
    assert ivan is not None and ivan.open_items == 2
    only_group, n = await mrepo.items(None, False, -1002, 0, 30, person_id=10)
    assert [v.id for v in only_group] == [ids["req"]] and n == 1


async def test_open_counts(repo: Repo, prepo: ProcessingRepo, mrepo: MiniAppRepo) -> None:
    from dbhelpers import item

    ids = await _items(repo, prepo)
    today = date(2026, 11, 14)
    await item(repo, prepo, 5, "late", "promise_mine", chat_id=-1001, due=today - timedelta(days=3))
    await item(repo, prepo, 6, "now", "request_to_me", chat_id=-1002, due=today)
    await sql(repo, "UPDATE items SET status='snoozed' WHERE id = :i", i=ids["q"])
    # отложенный с прошедшим сроком — не просрочен
    late_snoozed = await item(
        repo, prepo, 7, "ls", "promise_mine", chat_id=-1001, due=today - timedelta(days=9)
    )
    await sql(repo, "UPDATE items SET status='snoozed' WHERE id = :i", i=late_snoozed)
    await sql(repo, "UPDATE items SET status='done' WHERE id = :i", i=ids["theirs"])
    counts = await mrepo.open_counts(None, None, today)
    assert counts == {
        "promise_mine": (3, 1, 0),
        "request_to_me": (2, 0, 1),
        "question_to_me": (1, 0, 0),
    }
    assert await mrepo.open_counts(-1001, None, today) == {"promise_mine": (3, 1, 0)}


async def _corpus(repo: Repo) -> None:
    await chat(repo, chat_id=-1001, title="Работа", kind=ChatKind.SUPERGROUP)
    await chat(repo, chat_id=-1002, title="Дом", kind=ChatKind.SUPERGROUP)
    await repo.upsert_person(PersonInfo(10, "Иван", None, None, False))
    await msg(repo, 1, NOW - timedelta(days=10), chat_id=-1001, text_="Пришлю договор завтра")
    await msg(
        repo, 2, NOW - timedelta(days=2), chat_id=-1001, text_="По договору всё ок", sender_id=10
    )
    await msg(repo, 3, NOW - timedelta(days=1), chat_id=-1002, text_="Подписали договоры с банком")
    await msg(repo, 4, NOW - timedelta(days=1), chat_id=-1002, text_="Купить хлеба")
    await msg(repo, 5, NOW, chat_id=-1001, text_="Send the contract please", sender_id=10)


async def test_search_russian_morphology(repo: Repo, mrepo: MiniAppRepo) -> None:
    await _corpus(repo)
    hits, total = await mrepo.search("договор", None, None, None, 0, 30)
    assert total == 3 and [h.message_id for h in hits] == [3, 2, 1]  # новые первыми
    assert hits[1].chat_title == "Работа" and hits[1].sender_name == "Иван"


async def test_search_english(repo: Repo, mrepo: MiniAppRepo) -> None:
    await _corpus(repo)
    hits, _ = await mrepo.search("contracts", None, None, None, 0, 30)
    assert [h.message_id for h in hits] == [5]


async def test_search_filters_chat_and_dates(repo: Repo, mrepo: MiniAppRepo) -> None:
    await _corpus(repo)
    in_chat, _ = await mrepo.search("договор", -1001, None, None, 0, 30)
    assert [h.message_id for h in in_chat] == [2, 1]
    recent, total = await mrepo.search(
        "договор", None, NOW - timedelta(days=3), NOW - timedelta(hours=12), 0, 30
    )
    assert [h.message_id for h in recent] == [3, 2] and total == 2


async def test_search_snippet_markers(repo: Repo, mrepo: MiniAppRepo) -> None:
    await _corpus(repo)
    hits, _ = await mrepo.search("хлеб", None, None, None, 0, 30)
    assert hits[0].snippet == "Купить \x02хлеба\x03"


async def test_search_nothing(repo: Repo, mrepo: MiniAppRepo) -> None:
    await _corpus(repo)
    assert await mrepo.search("самолёт", None, None, None, 0, 30) == ([], 0)


async def test_reports_daily_only_newest_first(repo: Repo, mrepo: MiniAppRepo) -> None:
    from decimal import Decimal

    from diane.storage.reports import ReportsRepo

    rr = ReportsRepo(repo._sf)  # noqa: SLF001
    day = timedelta(days=1)
    old = await rr.save(
        "daily", NOW - 2 * day, NOW - day, "<b>старый</b>", [1, 2], None, Decimal(0)
    )
    await rr.save("today", NOW - day, NOW, "сейчас", [], None, Decimal(0))
    new = await rr.save("daily", NOW - day, NOW, "<b>новый</b>", [3], "m", Decimal(0))
    views, total = await mrepo.reports(0, 30)
    assert [v.id for v in views] == [new, old] and total == 2
    assert views[0].text == ""  # в списке без текста
    full = await mrepo.report(old)
    assert full is not None and full.text == "<b>старый</b>" and full.item_ids == [1, 2]
    assert await mrepo.report(new + 100) is None
    today = await mrepo.report(new - 1)  # итог «сейчас» в архиве не показываем
    assert today is None


MSK = ZoneInfo("Europe/Moscow")


async def _people(repo: Repo) -> None:
    for pid, name, bot, label in [
        (10, "Иван", False, None),
        (11, "Бот", True, None),
        (12, "Спамер", False, "ignore"),
        (13, "Аня", False, "important"),
    ]:
        await repo.upsert_person(PersonInfo(pid, name, None, f"u{pid}", bot))
        await chat(repo, chat_id=pid, kind=ChatKind.PRIVATE, title=name)
        if label:
            await sql(repo, "UPDATE people SET label=:l WHERE id=:i", l=label, i=pid)
    await chat(repo, chat_id=-1001, kind=ChatKind.GROUP, title="Группа")
    # Иван: 3 сообщения за 30 дней, Аня: 1 и одно старое
    for k in range(3):
        await msg(repo, k + 1, NOW - timedelta(days=k + 1), chat_id=10, sender_id=10)
    await msg(repo, 1, NOW - timedelta(days=2), chat_id=13, sender_id=13)
    await msg(repo, 2, NOW - timedelta(days=60), chat_id=13, sender_id=1, outgoing=True)
    await msg(repo, 1, NOW, chat_id=-1001, sender_id=10)


async def test_people_private_only_no_bots_no_ignore(repo: Repo, mrepo: MiniAppRepo) -> None:
    await _people(repo)
    people, total = await mrepo.people(None, NOW, 0, 30)
    assert [p.id for p in people] == [10, 13] and total == 2
    ivan = people[0]
    assert ivan.name == "Иван" and ivan.messages_30d == 3 and ivan.chat_id == 10
    assert ivan.last_contact == NOW - timedelta(days=1)
    assert people[1].label == "important"
    found, _ = await mrepo.people("АНЯ", NOW, 0, 30)
    assert [p.id for p in found] == [13]
    by_username, _ = await mrepo.people("@u10", NOW, 0, 30)
    assert [p.id for p in by_username] == [10]


async def test_people_important_from_stats_and_label(repo: Repo, mrepo: MiniAppRepo) -> None:
    await _people(repo)
    people, _ = await mrepo.people(None, NOW, 0, 30)
    assert {p.id: p.important for p in people} == {10: False, 13: True}  # 13 — меткой
    s = compute([Msg(NOW - timedelta(days=1), False)], NOW, timedelta(hours=6))
    await PeopleRepo(repo._sf).save_stats({10: (s, 1, True)}, NOW)  # noqa: SLF001
    people, _ = await mrepo.people(None, NOW, 0, 30)
    assert {p.id: p.important for p in people} == {10: True, 13: True}
    p = await mrepo.person(10, NOW)
    assert p is not None and p.important


async def test_people_use_year_history(repo: Repo, mrepo: MiniAppRepo) -> None:
    """Счётчики за 12 месяцев (`message_meta`) тоже считаются: давний контакт виден."""
    await _people(repo)
    await repo.upsert_person(PersonInfo(14, "Олег", None, None, False))
    await chat(repo, chat_id=14, kind=ChatKind.PRIVATE, title="Олег")
    old = NOW - timedelta(days=100)
    # то же сообщение Ивана в обеих таблицах — одно
    await repo.save_meta(
        [
            (14, 1, old, False),
            (14, 2, old + timedelta(days=7), True),
            (10, 1, NOW - timedelta(days=1), False),
        ]
    )
    people, total = await mrepo.people(None, NOW, 0, 30)
    assert total == 3
    by_id = {p.id: p for p in people}
    assert by_id[14].messages_30d == 0 and by_id[14].last_contact == old + timedelta(days=7)
    assert by_id[10].messages_30d == 3
    weeks = await mrepo.person_weeks(14, NOW, MSK, 26)
    assert sum(w[1] for w in weeks) == 1 and sum(w[2] for w in weeks) == 1


async def test_person_by_id_includes_ignored(repo: Repo, mrepo: MiniAppRepo) -> None:
    """В списке «игнорировать» нет, но по id человек открывается: метку можно снять."""
    await _people(repo)
    await msg(repo, 1, NOW - timedelta(days=1), chat_id=12, sender_id=12)
    # статистика считает его важным, но «игнорировать» сильнее — как is_important этапа 5
    s = compute([Msg(NOW - timedelta(days=1), False)], NOW, timedelta(hours=6))
    await PeopleRepo(repo._sf).save_stats({12: (s, 1, True)}, NOW)  # noqa: SLF001
    p = await mrepo.person(12, NOW)
    assert p is not None and p.label == "ignore" and p.important is False


async def test_person_and_missing(repo: Repo, mrepo: MiniAppRepo) -> None:
    await _people(repo)
    p = await mrepo.person(13, NOW)
    assert p is not None and p.username == "u13" and p.messages_30d == 1
    assert await mrepo.person(11, NOW) is None  # бот
    assert await mrepo.person(999, NOW) is None


async def test_person_weeks_fills_zero_weeks(repo: Repo, mrepo: MiniAppRepo) -> None:
    await _people(repo)
    weeks = await mrepo.person_weeks(13, NOW, MSK, 12)
    assert len(weeks) == 12
    assert weeks[-1] == (date(2026, 11, 9), 1, 0)  # неделя с понедельника 9.11
    assert sum(w[1] + w[2] for w in weeks) == 2
    assert (date(2026, 9, 14), 0, 1) in weeks  # исходящее 60 дней назад — 15.09


async def test_person_weeks_monday_moscow(repo: Repo, mrepo: MiniAppRepo) -> None:
    await repo.upsert_person(PersonInfo(20, "Пётр", None, None, False))
    await chat(repo, chat_id=20, kind=ChatKind.PRIVATE, title="Пётр")
    # воскресенье 8.11 22:30 UTC = понедельник 9.11 01:30 по Москве
    await msg(repo, 1, datetime(2026, 11, 8, 22, 30, tzinfo=UTC), chat_id=20, sender_id=20)
    weeks = await mrepo.person_weeks(20, NOW, MSK, 2)
    assert weeks == [(date(2026, 11, 2), 0, 0), (date(2026, 11, 9), 1, 0)]


async def test_search_person_filter(repo: Repo, mrepo: MiniAppRepo) -> None:
    """С человеком: его сообщения в группах и весь личный чат с ним."""
    await _corpus(repo)
    await chat(repo, chat_id=10, kind=ChatKind.PRIVATE, title="Иван")
    await msg(repo, 6, NOW, chat_id=10, text_="Договор подписал", sender_id=1, outgoing=True)
    await msg(repo, 7, NOW, chat_id=-1002, text_="Где договор?", sender_id=11)
    hits, total = await mrepo.search("договор", None, None, None, 0, 30, person_id=10)
    # в _corpus все входящие — от Ивана (10); сообщение 7 — от другого
    assert {(h.chat_id, h.message_id) for h in hits} == {
        (-1001, 1),
        (-1001, 2),
        (-1002, 3),
        (10, 6),
    }
    assert total == 4


async def test_reports_include_weekly(repo: Repo, mrepo: MiniAppRepo) -> None:
    for kind, end in [("daily", NOW - timedelta(days=1)), ("weekly", NOW), ("today", NOW)]:
        await sql(
            repo,
            "INSERT INTO daily_reports (kind, window_start, window_end, text, item_ids)"
            " VALUES (:k, :s, :e, 'итог', '[]')",
            k=kind,
            s=end - timedelta(days=1),
            e=end,
        )
    views, total = await mrepo.reports(0, 30)
    assert [v.kind for v in views] == ["weekly", "daily"] and total == 2
    weekly = await mrepo.report(views[0].id)
    assert weekly is not None and weekly.kind == "weekly"


async def test_episode_by_id(repo: Repo, prepo: ProcessingRepo, mrepo: MiniAppRepo) -> None:
    ep = await _setup(repo, prepo)
    view = await mrepo.episode(ep)
    assert view is not None and view.id == ep and view.chat_id == CHAT
    assert [m.message_id for m in view.messages] == [1, 2, 3]
    assert view.messages[2].outgoing and view.messages[2].sender_name is None
    assert await mrepo.episode(ep + 1000) is None


async def test_focus_and_unanswered(repo: Repo, prepo: ProcessingRepo, mrepo: MiniAppRepo) -> None:
    from dbhelpers import item

    await chat(repo, kind=ChatKind.PRIVATE)
    old = NOW - timedelta(days=21)
    question = await item(repo, prepo, 1, "q", "question_to_me", end_at=old)
    await sql(repo, "update items set source_message_id=1")
    await item(repo, prepo, 2, "old", end_at=old + timedelta(days=1))
    due = await item(
        repo, prepo, 3, "due", "decision", due=NOW.date(), end_at=old + timedelta(days=2)
    )
    fresh = await item(repo, prepo, 4, "fresh", "request_to_me")

    async def ids(view: str) -> set[int]:
        rows, n = await mrepo.priorities(view, NOW, timedelta(days=3), 7, None, None, 0, 30)
        assert n == len(rows)
        return {r.id for r in rows}

    assert await ids("focus") == {fresh, due}
    assert await ids("unanswered") == {question}
    await msg(repo, 5, NOW, outgoing=True)
    assert not await ids("unanswered")
    assert (await mrepo.items(None, False, None, 0, 30))[1] == 4


async def test_old_unanswered_promise_is_visible(
    repo: Repo, prepo: ProcessingRepo, mrepo: MiniAppRepo
) -> None:
    from dbhelpers import item

    await chat(repo, kind=ChatKind.PRIVATE)
    old = NOW - timedelta(days=21)
    i = await item(repo, prepo, 1, "call", end_at=old, due=old.date())
    await sql(repo, "update messages set is_outgoing=true")
    await sql(repo, "update items set source_message_id=1")
    rows, _ = await mrepo.priorities("focus", NOW, timedelta(days=3), 7, None, None, 0, 30)
    assert [r.id for r in rows] == [i]
