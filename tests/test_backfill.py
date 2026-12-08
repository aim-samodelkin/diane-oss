from datetime import UTC, datetime, timedelta

import pytest
from fakes import FakeRepo

from diane.reader.backfill import BackfillConfig, backfill_all, backfill_chat, catch_up
from diane.reader.service import ReaderService
from diane.reader.types import (
    ChatInfo,
    ChatKind,
    ChatMode,
    DialogInfo,
    FloodWait,
    MessageInfo,
    PersonInfo,
)

NOW = datetime(2026, 11, 13, 12, 0, tzinfo=UTC)
SINCE = NOW - timedelta(days=30)
SECRET = "секретный-текст-сообщения"


def chat(chat_id: int = 100) -> ChatInfo:
    return ChatInfo(
        id=chat_id,
        kind=ChatKind.PRIVATE,
        title="Личное-имя",
        participants=2,
        is_bot=False,
        is_self=False,
    )


def msg(chat_id: int, message_id: int, date: datetime = NOW) -> MessageInfo:
    return MessageInfo(
        chat_id=chat_id,
        message_id=message_id,
        sender_id=5,
        date=date,
        text=SECRET,
        reply_to=None,
        is_outgoing=False,
        media_type=None,
        media_meta={},
    )


class FakeSource:
    """Отдаёт заранее заданные сообщения по чатам; можно подложить сбои."""

    def __init__(self, data: dict[int, list[MessageInfo]]) -> None:
        self.data = {k: sorted(v, key=lambda m: -m.message_id) for k, v in data.items()}
        self.calls: list[tuple[int, int, int]] = []
        self.newer_calls: list[tuple[int, int, int]] = []
        self.errors: dict[int, list[Exception]] = {}

    async def fetch(
        self, chat: ChatInfo, offset_id: int, limit: int
    ) -> list[tuple[MessageInfo, PersonInfo | None]]:
        self.calls.append((chat.id, offset_id, limit))
        queue = self.errors.get(chat.id)
        if queue:
            raise queue.pop(0)
        older = [
            m for m in self.data.get(chat.id, []) if offset_id == 0 or m.message_id < offset_id
        ]
        return [(m, None) for m in older[:limit]]

    async def fetch_newer(
        self, chat: ChatInfo, min_id: int, limit: int
    ) -> list[tuple[MessageInfo, PersonInfo | None]]:
        self.newer_calls.append((chat.id, min_id, limit))
        queue = self.errors.get(chat.id)
        if queue:
            raise queue.pop(0)
        newer = sorted(
            (m for m in self.data.get(chat.id, []) if m.message_id > min_id),
            key=lambda m: m.message_id,
        )
        return [(m, None) for m in newer[:limit]]


def dialog(c: ChatInfo, top: int | None = None, last: datetime | None = None) -> DialogInfo:
    return DialogInfo(chat=c, top_message_id=top, last_date=last)


class Notes:
    def __init__(self) -> None:
        self.texts: list[str] = []

    async def send(self, text: str) -> None:
        self.texts.append(text)


class Sleeps:
    def __init__(self) -> None:
        self.values: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.values.append(seconds)


def cfg() -> BackfillConfig:
    return BackfillConfig(
        since=SINCE, batch_size=100, batch_pause=1.0, chat_pause=5.0, floodwait_margin=1.2
    )


def setup() -> tuple[FakeRepo, ReaderService, Sleeps]:
    repo = FakeRepo()
    return repo, ReaderService(repo, 1, 100), Sleeps()


async def test_backfill_fetches_in_batches() -> None:
    repo, service, sleep = setup()
    source = FakeSource({100: [msg(100, i) for i in range(1, 251)]})
    added = await backfill_chat(source, service, repo, chat(), cfg(), sleep)
    assert added == 250
    assert len(source.calls) == 4
    assert [c[1] for c in source.calls] == [0, 151, 51, 1]
    assert len(repo.messages) == 250
    state = repo.backfill[100]
    assert state.done and state.messages == 250


async def test_backfill_stops_at_since() -> None:
    repo, service, sleep = setup()
    old = SINCE - timedelta(days=1)
    data = [msg(100, 10, NOW), msg(100, 9, NOW), msg(100, 8, old), msg(100, 7, old)]
    source = FakeSource({100: data})
    added = await backfill_chat(source, service, repo, chat(), cfg(), sleep)
    assert added == 2
    assert {k[1] for k in repo.messages} == {10, 9}
    assert repo.backfill[100].done
    assert len(source.calls) == 1


async def test_backfill_resumes_from_saved_offset() -> None:
    repo, service, sleep = setup()
    await repo.save_backfill_state(100, 150, False, 5)
    source = FakeSource({100: [msg(100, i) for i in range(1, 200)]})
    await backfill_chat(source, service, repo, chat(), cfg(), sleep)
    assert source.calls[0][1] == 150


async def test_floodwait_sleeps_with_margin() -> None:
    repo, service, sleep = setup()
    source = FakeSource({100: [msg(100, 1)]})
    source.errors[100] = [FloodWait(10)]
    added = await backfill_chat(source, service, repo, chat(), cfg(), sleep)
    assert added == 1
    assert any(v >= 17 for v in sleep.values)
    assert source.calls[0] == source.calls[1]


async def test_backfill_all_skips_off_and_done_chats() -> None:
    repo, service, sleep = setup()
    chats = [chat(1), chat(2), chat(3)]
    for c in chats:
        await service.sync_chat(c)
    repo.chats[2] = (chats[1], ChatMode.OFF)
    service._modes[2] = ChatMode.OFF  # noqa: SLF001
    await repo.save_backfill_state(3, 1, True, 1)
    source = FakeSource({i: [msg(i, 1)] for i in (1, 2, 3)})
    await backfill_all(source, service, repo, [dialog(c) for c in chats], cfg(), Notes(), sleep)
    assert {c[0] for c in source.calls} == {1}


async def test_backfill_all_continues_after_chat_error() -> None:
    repo, service, sleep = setup()
    notes = Notes()
    source = FakeSource({1: [msg(1, 1)], 2: [msg(2, 1)]})
    source.errors[1] = [RuntimeError(SECRET)]
    await backfill_all(
        source, service, repo, [dialog(chat(1)), dialog(chat(2))], cfg(), notes, sleep
    )
    assert (2, 1) in repo.messages
    assert 1 not in repo.backfill or not repo.backfill[1].done
    # отдельного сообщения про каждый сбой нет: только число ошибок в итоге
    assert len(notes.texts) == 1
    assert "закончена" in notes.texts[0] and "ошибок 1" in notes.texts[0]
    assert all(SECRET not in t for t in notes.texts)


async def test_notifications_have_no_message_text() -> None:
    repo, service, sleep = setup()
    notes = Notes()
    chats = [chat(i) for i in range(1, 31)]
    source = FakeSource({i: [msg(i, 1)] for i in range(1, 31)})
    await backfill_all(source, service, repo, [dialog(c) for c in chats], cfg(), notes, sleep)
    assert len(notes.texts) == 2  # старт и итог
    assert all(SECRET not in t and "Личное-имя" not in t for t in notes.texts)


async def test_small_queue_without_news_sends_nothing() -> None:
    # Обычный перезапуск: пара чатов в очереди, новых сообщений нет — Алексу не пишем.
    repo, service, sleep = setup()
    notes = Notes()
    chats = [chat(1), chat(2)]
    source = FakeSource({})

    await backfill_all(source, service, repo, [dialog(c) for c in chats], cfg(), notes, sleep)

    assert notes.texts == []
    assert repo.backfill[1].done and repo.backfill[2].done


async def test_quiet_chats_are_marked_done_without_requests() -> None:
    repo, service, sleep = setup()
    old = SINCE - timedelta(days=3)
    dialogs = [
        dialog(chat(1), top=5, last=old),  # тихий чат: последнее сообщение старше окна
        dialog(chat(2), top=5, last=NOW),
        dialog(chat(3)),  # даты нет — грузим как обычно
    ]
    for d in dialogs:
        await service.sync_chat(d.chat)
    source = FakeSource({i: [msg(i, 5)] for i in (1, 2, 3)})

    await backfill_all(source, service, repo, dialogs, cfg(), Notes(), sleep)

    assert {c[0] for c in source.calls} == {2, 3}
    assert repo.backfill[1].done and repo.backfill[1].messages == 0
    assert repo.backfill[1].oldest_message_id is None


async def test_quiet_chat_with_unfinished_history_is_still_loaded() -> None:
    repo, service, sleep = setup()
    old = SINCE - timedelta(days=3)
    await service.sync_chat(chat(1))
    await repo.save_backfill_state(1, 9, False, 1)
    source = FakeSource({1: [msg(1, 5, old)]})

    await backfill_all(source, service, repo, [dialog(chat(1), last=old)], cfg(), Notes(), sleep)

    assert source.calls == [(1, 9, 100)]


class Clock:
    """Часы для теста: идут только во время пауз (sleep)."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.values: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.values.append(seconds)
        self.now += seconds


async def test_progress_is_sent_by_time_not_by_chat_count() -> None:
    repo, service, _ = setup()
    clock, notes = Clock(), Notes()
    n = 4013
    chats = [chat(i) for i in range(1, n + 1)]
    source = FakeSource({i: [msg(i, 1)] for i in range(1, n + 1)})
    started = clock.now

    await backfill_all(
        source, service, repo, [dialog(c) for c in chats], cfg(), notes, clock.sleep, clock
    )

    duration = clock.now - started
    interval = cfg().notify_interval
    assert interval == 1800
    assert len(notes.texts) <= 1 + duration / interval + 1
    assert len(notes.texts) >= 3  # старт, хотя бы один прогресс, итог
    assert "готово" in notes.texts[1]
    assert notes.texts[-1].startswith("Загрузка истории закончена: чатов 4013 из 4013")


async def test_small_queue_sends_only_final_message() -> None:
    repo, service, sleep = setup()
    notes = Notes()
    chats = [chat(i) for i in range(1, 20)]
    source = FakeSource({i: [msg(i, 1)] for i in range(1, 20)})

    await backfill_all(source, service, repo, [dialog(c) for c in chats], cfg(), notes, sleep)

    assert len(notes.texts) == 1
    assert "закончена" in notes.texts[0]


# --- догрузка пропущенного после перезапуска ---


async def stored_chat(repo: FakeRepo, service: ReaderService, chat_id: int, upto: int) -> None:
    """Чат с загруженной историей: сообщения 1..upto в базе, состояние done."""
    await service.sync_chat(chat(chat_id))
    for i in range(1, upto + 1):
        await repo.save_message(msg(chat_id, i))
    await repo.save_backfill_state(chat_id, 1, True, upto)


async def test_catch_up_fetches_messages_newer_than_stored() -> None:
    repo, service, sleep = setup()
    await stored_chat(repo, service, 1, 100)
    source = FakeSource({1: [msg(1, i) for i in range(1, 121)]})
    stored = await repo.max_message_ids()

    added = await catch_up(source, service, repo, [dialog(chat(1), top=120)], stored, cfg(), sleep)

    assert added == 20
    assert source.newer_calls == [(1, 100, 100)]
    assert {k[1] for k in repo.messages if k[0] == 1} == set(range(1, 121))
    assert source.calls == []  # назад по истории не ходим


async def test_catch_up_skips_chat_without_new_messages() -> None:
    repo, service, sleep = setup()
    await stored_chat(repo, service, 1, 100)
    source = FakeSource({1: [msg(1, i) for i in range(1, 101)]})

    added = await catch_up(
        source, service, repo, [dialog(chat(1), top=100)], {1: 100}, cfg(), sleep
    )

    assert added == 0
    assert source.newer_calls == []


async def test_catch_up_goes_in_batches_with_pause() -> None:
    repo, service, sleep = setup()
    await stored_chat(repo, service, 1, 10)
    source = FakeSource({1: [msg(1, i) for i in range(1, 16)]})
    small = cfg()
    small.batch_size = 2

    added = await catch_up(source, service, repo, [dialog(chat(1), top=15)], {1: 10}, small, sleep)

    assert added == 5
    assert [c[1] for c in source.newer_calls] == [10, 12, 14]
    assert sleep.values == [1.0, 1.0]


async def test_catch_up_uses_snapshot_not_live_messages() -> None:
    # Пока шёл список чатов, живой обработчик уже сохранил сообщение 130. Пропущенные
    # 101..120 всё равно догружаем: граница — снимок базы до подписки на события.
    repo, service, sleep = setup()
    await stored_chat(repo, service, 1, 100)
    await repo.save_message(msg(1, 130))
    source = FakeSource({1: [msg(1, i) for i in range(1, 121)]})

    added = await catch_up(
        source, service, repo, [dialog(chat(1), top=120)], {1: 100}, cfg(), sleep
    )

    assert added == 20
    assert source.newer_calls[0][1] == 100


async def test_catch_up_skips_off_and_never_loaded_chats() -> None:
    repo, service, sleep = setup()
    await stored_chat(repo, service, 1, 10)
    repo.chats[1] = (chat(1), ChatMode.OFF)
    service._modes[1] = ChatMode.OFF  # noqa: SLF001
    await service.sync_chat(chat(2))  # истории ещё нет: её загрузит backfill_all
    source = FakeSource({1: [msg(1, 11)], 2: [msg(2, 5)]})

    await catch_up(
        source,
        service,
        repo,
        [dialog(chat(1), top=11), dialog(chat(2), top=5)],
        {1: 10},
        cfg(),
        sleep,
    )

    assert source.newer_calls == []


async def test_catch_up_also_covers_unfinished_history() -> None:
    # Загрузка шла назад и не закончилась; новое сверху всё равно надо догрузить.
    repo, service, sleep = setup()
    await service.sync_chat(chat(1))
    await repo.save_message(msg(1, 50))
    await repo.save_backfill_state(1, 50, False, 1)
    source = FakeSource({1: [msg(1, i) for i in range(1, 56)]})

    added = await catch_up(source, service, repo, [dialog(chat(1), top=55)], {1: 50}, cfg(), sleep)

    assert added == 5
    assert repo.backfill[1].oldest_message_id == 50  # прогресс загрузки назад не тронут


async def test_catch_up_reopens_loaded_chat_with_nothing_stored() -> None:
    # Чат загружен (done), но за окно в нём ничего не было, а пока reader стоял —
    # пришло сообщение. Сохранённого максимума нет, поэтому отдаём чат обычной загрузке.
    repo, service, sleep = setup()
    await service.sync_chat(chat(1))
    await repo.save_backfill_state(1, None, True, 0)
    source = FakeSource({1: [msg(1, 7, NOW)]})

    await catch_up(source, service, repo, [dialog(chat(1), top=7, last=NOW)], {}, cfg(), sleep)
    assert not repo.backfill[1].done
    await backfill_all(
        source, service, repo, [dialog(chat(1), top=7, last=NOW)], cfg(), Notes(), sleep
    )

    assert (1, 7) in repo.messages


async def test_catch_up_keeps_quiet_loaded_chat_done() -> None:
    repo, service, sleep = setup()
    await service.sync_chat(chat(1))
    await repo.save_backfill_state(1, None, True, 0)
    source = FakeSource({1: []})
    old = SINCE - timedelta(days=5)

    await catch_up(source, service, repo, [dialog(chat(1), top=7, last=old)], {}, cfg(), sleep)

    assert repo.backfill[1].done
    assert source.newer_calls == [] and source.calls == []


async def test_catch_up_waits_floodwait_and_goes_on_after_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    repo, service, sleep = setup()
    await stored_chat(repo, service, 1, 10)
    await stored_chat(repo, service, 2, 10)
    await stored_chat(repo, service, 3, 10)
    source = FakeSource({i: [msg(i, j) for j in range(1, 13)] for i in (1, 2, 3)})
    source.errors[1] = [FloodWait(10)]
    source.errors[2] = [RuntimeError(SECRET)]
    dialogs = [dialog(chat(i), top=12) for i in (1, 2, 3)]

    added = await catch_up(source, service, repo, dialogs, {1: 10, 2: 10, 3: 10}, cfg(), sleep)

    assert added == 4  # чаты 1 и 3
    assert pytest.approx(17.0) in sleep.values
    assert 5.0 in sleep.values  # пауза между чатами
    assert "RuntimeError" in caplog.text and SECRET not in caplog.text
