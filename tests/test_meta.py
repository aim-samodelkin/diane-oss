"""Загрузка счётчиков личных чатов за 12 месяцев: только дата и направление."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from fakes import FakeRepo
from test_backfill import FakeSource, Notes, Sleeps, dialog, msg

from diane.reader.backfill import BackfillConfig
from diane.reader.meta import meta_backfill_all
from diane.reader.types import ChatInfo, ChatKind, ChatMode, FloodWait, PersonInfo
from diane.storage.repo import BackfillState

NOW = datetime(2026, 11, 13, 12, 0, tzinfo=UTC)
SINCE = NOW - timedelta(days=365)
SECRET = "секретный-текст-сообщения"


def private(chat_id: int = 100, **kw: object) -> ChatInfo:
    base = ChatInfo(
        id=chat_id,
        kind=ChatKind.PRIVATE,
        title="Личное-имя",
        participants=2,
        is_bot=False,
        is_self=False,
    )
    return replace(base, **kw)  # type: ignore[arg-type]


def cfg() -> BackfillConfig:
    return BackfillConfig(
        since=SINCE, batch_size=100, batch_pause=1.0, chat_pause=5.0, floodwait_margin=1.2
    )


def repo_with(*chats: ChatInfo, mode: ChatMode = ChatMode.FULL) -> FakeRepo:
    repo = FakeRepo()
    for c in chats:
        repo.chats[c.id] = (c, mode)
    return repo


async def run(
    source: FakeSource, repo: FakeRepo, dialogs: list, excluded: frozenset[int] = frozenset()
) -> tuple[Notes, Sleeps]:
    notes, sleeps = Notes(), Sleeps()
    await meta_backfill_all(source, repo, dialogs, cfg(), notes, sleeps, excluded=excluded)
    return notes, sleeps


async def test_meta_saves_only_date_and_direction() -> None:
    c = private()
    m = replace(msg(100, 7, NOW - timedelta(days=200)), is_outgoing=True)
    repo = repo_with(c)
    await run(FakeSource({100: [m]}), repo, [dialog(c, 7, NOW)])
    assert repo.meta == {(100, 7): (100, 7, m.date, True)}
    assert all(SECRET not in str(v) for v in repo.meta.values())
    assert not repo.messages  # в таблицу сообщений ничего не пишем


async def test_meta_only_private_not_bots_not_self_not_excluded() -> None:
    group = replace(private(-5), kind=ChatKind.GROUP)
    bot = private(101, is_bot=True)
    me = private(102, is_self=True)
    service = private(777000)
    off = private(103)
    repo = repo_with(group, bot, me, service)
    repo.chats[off.id] = (off, ChatMode.OFF)
    source = FakeSource({k: [msg(k, 1)] for k in (-5, 101, 102, 777000, 103)})
    await run(
        source,
        repo,
        [dialog(c, 1, NOW) for c in (group, bot, me, service, off)],
        excluded=frozenset({777000}),
    )
    assert source.calls == []


async def test_meta_stops_at_since() -> None:
    c = private()
    fresh = msg(100, 2, NOW - timedelta(days=300))
    old = msg(100, 1, NOW - timedelta(days=400))
    repo = repo_with(c)
    await run(FakeSource({100: [fresh, old]}), repo, [dialog(c, 2, NOW)])
    assert list(repo.meta) == [(100, 2)]
    assert repo.meta_state[100].done


async def test_meta_quiet_chat_marked_done_without_fetch() -> None:
    c = private()
    repo = repo_with(c)
    source = FakeSource({100: [msg(100, 1, NOW - timedelta(days=500))]})
    await run(source, repo, [dialog(c, 1, NOW - timedelta(days=500))])
    assert source.calls == []
    assert repo.meta_state[100].done


async def test_meta_resumes_from_oldest() -> None:
    c = private()
    repo = repo_with(c)
    repo.meta_state[100] = BackfillState(100, 500, False, 400)
    source = FakeSource({100: [msg(100, i, NOW - timedelta(days=1)) for i in range(490, 510)]})
    await run(source, repo, [dialog(c, 509, NOW)])
    assert source.calls[0] == (100, 500, 100)
    assert set(repo.meta) == {(100, i) for i in range(490, 500)}


async def test_meta_floodwait_waits_with_margin() -> None:
    c = private()
    repo = repo_with(c)
    source = FakeSource({100: [msg(100, 1, NOW - timedelta(days=1))]})
    source.errors[100] = [FloodWait(300)]
    _, sleeps = await run(source, repo, [dialog(c, 1, NOW)])
    assert 365.0 in sleeps.values  # 300 × 1.2 + 5
    assert (100, 1) in repo.meta


async def test_meta_skips_done_chats() -> None:
    c = private()
    repo = repo_with(c)
    repo.meta_state[100] = BackfillState(100, 1, True, 10)
    source = FakeSource({100: [msg(100, 1)]})
    await run(source, repo, [dialog(c, 1, NOW)])
    assert source.calls == []


async def test_meta_upserts_counterpart_person() -> None:
    c = private()
    repo = repo_with(c)
    person = PersonInfo(id=100, first_name="Имя", last_name=None, username=None, is_bot=False)

    class WithPerson(FakeSource):
        async def fetch(self, chat, offset_id, limit):  # type: ignore[no-untyped-def]
            return [(m, person) for m, _ in await super().fetch(chat, offset_id, limit)]

    await run(WithPerson({100: [msg(100, 1, NOW - timedelta(days=1))]}), repo, [dialog(c, 1, NOW)])
    assert repo.people[100] == person


async def test_meta_notifies_without_names() -> None:
    chats = [private(200 + i) for i in range(25)]
    repo = repo_with(*chats)
    source = FakeSource({c.id: [msg(c.id, 1, NOW - timedelta(days=1))] for c in chats})
    notes, _ = await run(source, repo, [dialog(c, 1, NOW) for c in chats])
    assert notes.texts[0].startswith("Счётчики за 12 мес.")
    assert "25" in notes.texts[-1]
    assert all("Личное-имя" not in t for t in notes.texts)


async def test_meta_error_in_chat_does_not_stop_others() -> None:
    a, b = private(100), private(101)
    repo = repo_with(a, b)
    source = FakeSource({100: [msg(100, 1)], 101: [msg(101, 1, NOW - timedelta(days=1))]})
    source.errors[100] = [RuntimeError(SECRET)]
    notes, _ = await run(source, repo, [dialog(a, 1, NOW), dialog(b, 1, NOW)])
    assert (101, 1) in repo.meta
    assert all(SECRET not in t for t in notes.texts)
