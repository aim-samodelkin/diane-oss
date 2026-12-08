from datetime import date, timedelta

import pytest
import pytest_asyncio
from dbhelpers import NOW, chat, item, msg, sql

from diane.people.stats import Msg, compute
from diane.reader.types import ChatKind, ChatMode
from diane.storage.people import PeopleRepo
from diane.storage.processing import ProcessingRepo
from diane.storage.repo import Repo

pytestmark = pytest.mark.db

SINCE = NOW - timedelta(days=365)
GAP = timedelta(hours=6)


@pytest_asyncio.fixture
async def people(repo: Repo) -> PeopleRepo:
    return PeopleRepo(repo._sf)  # noqa: SLF001


async def _private(repo: Repo, chat_id: int, mode: ChatMode = ChatMode.FULL) -> None:
    await chat(repo, chat_id, mode=mode, kind=ChatKind.PRIVATE, title=f"Человек {chat_id}")


async def test_stats_rows_dedup_messages_and_meta(repo: Repo, people: PeopleRepo) -> None:
    await _private(repo, 500)
    at = NOW - timedelta(days=2)
    await msg(repo, 1, at, chat_id=500, outgoing=True)
    await repo.save_meta([(500, 1, at, True), (500, 0, NOW - timedelta(days=200), False)])
    rows = await people.stats_rows(SINCE)
    assert sorted(rows[500], key=lambda m: m.at) == [
        Msg(NOW - timedelta(days=200), False),
        Msg(at, True),
    ]


async def test_stats_rows_private_only_and_since(repo: Repo, people: PeopleRepo) -> None:
    await _private(repo, 500)
    await _private(repo, 501, mode=ChatMode.OFF)
    await chat(repo, -5)
    await msg(repo, 1, NOW, chat_id=-5)
    await msg(repo, 1, NOW, chat_id=501)
    await repo.save_meta([(500, 1, NOW - timedelta(days=400), False)])
    assert await people.stats_rows(SINCE) == {}


async def test_save_stats_upsert_and_prune(repo: Repo, people: PeopleRepo) -> None:
    await _private(repo, 500)
    await _private(repo, 501)
    s = compute([Msg(NOW - timedelta(days=1), False)], NOW, GAP)
    await people.save_stats({500: (s, 1, True), 501: (s, 2, False)}, NOW)
    await people.save_stats({500: (s, 1, False)}, NOW)
    rows = await sql(repo, "SELECT chat_id, important_auto, msgs_7d FROM contact_stats")
    assert rows == [(500, False, 1)]


async def test_job_runs(repo: Repo, people: PeopleRepo) -> None:
    assert await people.last_slot("stats") is None
    await people.mark_run("stats", NOW - timedelta(hours=1), NOW)
    await people.mark_run("stats", NOW, NOW)
    assert await people.last_slot("stats") == NOW


async def _stats_for(people: PeopleRepo, *chat_ids: int, important: bool = False) -> None:
    s = compute([Msg(NOW - timedelta(days=3), False)], NOW, GAP)
    await people.save_stats({c: (s, i + 1, important) for i, c in enumerate(chat_ids)}, NOW)


async def test_person_rows_flags(repo: Repo, prepo: ProcessingRepo, people: PeopleRepo) -> None:
    await _private(repo, 500)
    await _private(repo, 501)
    await msg(repo, 1, NOW - timedelta(days=4), chat_id=500, text_="как дела?")
    await msg(repo, 2, NOW - timedelta(days=3), chat_id=500, text_="ну так что", outgoing=True)
    await msg(repo, 3, NOW - timedelta(days=3, hours=1), chat_id=501, text_="приедешь?")
    await item(repo, prepo, 4, key="r", type_="request_to_me", chat_id=500)
    await _stats_for(people, 500, 501, important=True)
    await sql(repo, "INSERT INTO people (id, is_bot, label) VALUES (501, false, 'ignore')")
    rows = {r.chat_id: r for r in await people.person_rows()}
    assert rows[500].name == "Человек 500"
    assert rows[500].last_text_question is False  # последнее входящее без «?»
    assert rows[500].open_ask_item is True
    assert rows[500].important is True
    assert rows[501].last_text_question is True
    assert rows[501].label == "ignore" and rows[501].important is False
    assert rows[500].stats.msgs_7d == 1


async def test_person_rows_label_important(repo: Repo, people: PeopleRepo) -> None:
    await _private(repo, 500)
    await _stats_for(people, 500, important=False)
    await sql(repo, "INSERT INTO people (id, is_bot, label) VALUES (500, false, 'important')")
    assert (await people.person_rows())[0].important is True


async def test_item_counts(repo: Repo, prepo: ProcessingRepo, people: PeopleRepo) -> None:
    await chat(repo)
    await item(repo, prepo, 1, key="a", due=date(2026, 11, 1))
    await item(repo, prepo, 2, key="b", due=date(2026, 12, 1))
    await item(repo, prepo, 3, key="c")
    assert await people.item_counts(date(2026, 11, 14)) == (3, 1)


# --- карточки ---

from dbhelpers import episode, rec  # noqa: E402

from diane.people.memory import Card  # noqa: E402


async def _analyzed(repo: Repo, prepo: ProcessingRepo, mid: int, chat_id: int) -> int:
    ep = await episode(repo, prepo, mid, NOW - timedelta(days=10 - mid % 10), chat_id)
    await prepo.save_analysis(ep, rec(2, f"разговор {mid}"), [], [], [], 1)
    return ep


def _card(who: str = "Коллега") -> Card:
    return Card(who=who, topics=[], open=[], recent=[], style="")


async def test_memory_targets_only_new_episodes(
    repo: Repo, prepo: ProcessingRepo, people: PeopleRepo
) -> None:
    await _private(repo, 500)
    await chat(repo, -7, title="Группа")
    e1 = await _analyzed(repo, prepo, 1, 500)
    e2 = await _analyzed(repo, prepo, 2, 500)
    g1 = await _analyzed(repo, prepo, 3, -7)
    await item(repo, prepo, 4, key="r", type_="request_to_me", chat_id=500)
    targets = {t.target_id: t for t in await people.memory_targets(10, 40)}
    assert set(targets) == {500, -7}
    t = targets[500]
    assert t.kind == "person" and t.name == "Человек 500" and t.old is None
    assert [e.id for e in t.episodes][:2] == [e1, e2]
    assert t.episodes[0].summary == "разговор 1"
    assert t.open_items == ["Просят меня: пункт r"]
    assert targets[-7].kind == "chat" and [e.id for e in targets[-7].episodes] == [g1]

    last = max(e.id for e in t.episodes)
    await people.save_card(
        kind="person", target_id=500, card=_card(), text="Кто: Коллега",
        prompt_version="abc", model="m", last_episode_id=last, version=1, now=NOW,
    )  # fmt: skip
    targets = {t.target_id: t for t in await people.memory_targets(10, 40)}
    assert 500 not in targets
    e5 = await _analyzed(repo, prepo, 5, 500)
    t = {t.target_id: t for t in await people.memory_targets(10, 40)}[500]
    assert [e.id for e in t.episodes] == [e5]
    assert t.old == _card() and t.old_version == 1
    assert await people.card("person", 500) == ("Кто: Коллега", NOW)


async def test_memory_targets_skip_bots_ignored_off(
    repo: Repo, prepo: ProcessingRepo, people: PeopleRepo
) -> None:
    await _private(repo, 500)
    await _private(repo, 501)
    await chat(repo, -7, mode=ChatMode.OFF)
    for mid, cid in ((1, 500), (2, 501), (3, -7)):
        await _analyzed(repo, prepo, mid, cid)
    await sql(repo, "INSERT INTO people (id, is_bot, label) VALUES (501, false, 'ignore')")
    await sql(repo, "UPDATE chats SET is_bot = true WHERE id = 500")
    assert await people.memory_targets(10, 40) == []


async def test_memory_targets_important_first_and_limit(
    repo: Repo, prepo: ProcessingRepo, people: PeopleRepo
) -> None:
    await _private(repo, 500)
    await _private(repo, 501)
    for mid in (1, 2, 3):
        await _analyzed(repo, prepo, mid, 500)
    await _analyzed(repo, prepo, 4, 501)
    await sql(repo, "INSERT INTO people (id, is_bot, label) VALUES (501, false, 'important')")
    assert [t.target_id for t in await people.memory_targets(1, 40)] == [501]
    t = (await people.memory_targets(2, 2))[1]
    assert len(t.episodes) == 2  # последние max_episodes


# --- бот ---


async def test_set_label_creates_person_row(repo: Repo, people: PeopleRepo) -> None:
    await _private(repo, 500)
    view = await people.set_label(500, "important")
    assert view is not None and view.label == "important" and view.important
    assert view.stats is None and view.card_text is None
    assert await sql(repo, "SELECT first_name, label FROM people") == [("Человек 500", "important")]
    view = await people.set_label(500, None)
    assert view is not None and view.label is None
    assert await people.set_label(999, "ignore") is None
    await chat(repo, -7)
    assert await people.set_label(-7, "ignore") is None  # не личный чат


async def test_people_page_important_excludes_ignored(repo: Repo, people: PeopleRepo) -> None:
    for c in (500, 501, 502, 503):
        await _private(repo, c)
    s = compute([Msg(NOW - timedelta(days=3), False)], NOW, GAP)
    s2 = compute([Msg(NOW - timedelta(days=1), False)], NOW, GAP)
    await people.save_stats(
        {500: (s, 1, True), 501: (s2, 2, True), 502: (s, 3, False), 503: (s, 4, False)}, NOW
    )
    await people.set_label(501, "ignore")
    await people.set_label(503, "important")
    views, total = await people.people_page(None, 0, 10)
    assert [v.chat_id for v in views] == [500, 503] and total == 2
    found, n = await people.people_page("человек 50", 0, 10)
    assert n == 4 and {v.chat_id for v in found} == {500, 501, 502, 503}
    await people.save_card(
        kind="person", target_id=500, card=_card(), text="Кто: Коллега",
        prompt_version="abc", model="m", last_episode_id=1, version=1, now=NOW,
    )  # fmt: skip
    p = await people.person(500)
    assert p is not None and p.card_text == "Кто: Коллега" and p.important_auto
    assert p.stats is not None and p.stats.msgs_7d == 1
