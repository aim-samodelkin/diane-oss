"""Обвязка Telethon на фейковом клиенте: в Telegram тесты не ходят."""

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest
from fakes import FakeRepo
from telethon import utils
from telethon.errors import FloodWaitError
from telethon.tl import functions, types

from diane.reader.__main__ import load_chats
from diane.reader.service import ReaderService
from diane.reader.telegram import (
    DIALOGS_FLOOD_SLEEP,
    FolderReadError,
    TelethonHistory,
    client_folder_chat_ids,
    fill_group_sizes,
    handle_delete,
    handle_edit,
    handle_new_message,
    list_chats,
    retry_floodwait,
    run_handler,
)
from diane.reader.types import ChatInfo, ChatKind, ChatMode, FloodWait

SELF_ID = 1
NOW = datetime(2026, 11, 13, 12, 0, tzinfo=UTC)
SECRET_TEXT = "секретный текст переписки"


def user(id: int = 7) -> types.User:
    return types.User(id=id, first_name="Аня", last_name=None, username=None, bot=False)


def megagroup(id: int = 555, participants_count: int | None = None) -> types.Channel:
    return types.Channel(
        id=id,
        title="Группа",
        photo=types.ChatPhotoEmpty(),
        date=NOW,
        megagroup=True,
        participants_count=participants_count,
    )


def broadcast(id: int = 777) -> types.Channel:
    return types.Channel(
        id=id, title="Канал", photo=types.ChatPhotoEmpty(), date=NOW, broadcast=True
    )


def basic_chat(id: int = 321, participants_count: int = 12) -> types.Chat:
    return types.Chat(
        id=id,
        title="Чат",
        photo=types.ChatPhotoEmpty(),
        participants_count=participants_count,
        date=NOW,
        version=1,
    )


def message(
    id: int, peer: types.TypePeer, text: str = SECRET_TEXT, edit_date: datetime | None = None
) -> types.Message:
    return types.Message(
        id=id,
        peer_id=peer,
        date=NOW,
        message=text,
        from_id=types.PeerUser(user_id=7),
        edit_date=edit_date,
    )


@dataclass
class Participants:
    total: int


@dataclass
class FakeClient:
    """Только методы чтения, которые вызывает обвязка."""

    size: int = 5
    participants_calls: list[Any] = field(default_factory=list)
    dialogs: list[Any] = field(default_factory=list)
    batches: list[list[Any] | Exception] = field(default_factory=list)
    history_calls: list[tuple[Any, int, int]] = field(default_factory=list)
    newer_calls: list[tuple[Any, int, int]] = field(default_factory=list)
    flood_sleep_threshold: int = 0  # как у TelegramClient: build_client ставит 0

    async def get_participants(self, entity: Any, limit: int) -> Participants:
        assert limit == 0
        self.participants_calls.append(entity)
        return Participants(self.size)

    async def iter_dialogs(self) -> AsyncIterator[Any]:
        for d in self.dialogs:
            yield d

    async def get_input_entity(self, peer: int) -> str:
        return f"input:{peer}"

    async def iter_messages(
        self, entity: Any, limit: int, offset_id: int = 0, min_id: int = 0, reverse: bool = False
    ) -> AsyncIterator[Any]:
        if reverse:
            self.newer_calls.append((entity, min_id, limit))
        else:
            self.history_calls.append((entity, offset_id, limit))
        batch = self.batches.pop(0)
        if isinstance(batch, Exception):
            raise batch
        for m in batch:
            yield m


@dataclass
class FakeEvent:
    chat: Any = None
    sender: Any = None
    message: Any = None
    chat_id: int | None = None
    deleted_ids: list[int] = field(default_factory=list)
    chat_requests: int = 0

    async def get_chat(self) -> Any:
        self.chat_requests += 1
        return self.chat

    async def get_sender(self) -> Any:
        return self.sender


def new_event(entity: Any, msg: types.Message, sender: Any = None) -> FakeEvent:
    return FakeEvent(chat=entity, sender=sender, message=msg, chat_id=utils.get_peer_id(entity))


def service(repo: FakeRepo) -> ReaderService:
    return ReaderService(repo, SELF_ID, max_group_size=50)


class Sleeps:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


# --- новые сообщения ---


async def test_unknown_megagroup_gets_size_and_is_stored() -> None:
    repo, client = FakeRepo(), FakeClient(size=5)
    group = megagroup(participants_count=None)
    event = new_event(group, message(10, types.PeerChannel(channel_id=555)), sender=user())

    await handle_new_message(client, service(repo), SELF_ID, event)

    chat_id = utils.get_peer_id(group)
    assert client.participants_calls == [group]
    chat, mode = repo.chats[chat_id]
    assert (chat.kind, chat.participants, mode) == (ChatKind.SUPERGROUP, 5, ChatMode.MENTIONS)
    assert (chat_id, 10) in repo.messages
    assert 7 in repo.people


async def test_big_unknown_megagroup_is_off_and_not_saved() -> None:
    repo, client = FakeRepo(), FakeClient(size=500)
    group = megagroup(participants_count=None)
    event = new_event(group, message(10, types.PeerChannel(channel_id=555)))

    await handle_new_message(client, service(repo), SELF_ID, event)

    assert repo.chats[utils.get_peer_id(group)][1] is ChatMode.OFF
    assert repo.messages == {}


async def test_unknown_broadcast_channel_does_not_request_size() -> None:
    repo, client = FakeRepo(), FakeClient()
    chan = broadcast()
    event = new_event(chan, message(10, types.PeerChannel(channel_id=777)))

    await handle_new_message(client, service(repo), SELF_ID, event)

    assert client.participants_calls == []
    assert repo.chats[utils.get_peer_id(chan)][1] is ChatMode.OFF


async def test_known_chat_does_not_request_size() -> None:
    repo, client = FakeRepo(), FakeClient()
    group = megagroup(participants_count=None)
    svc = service(repo)
    chat = ChatInfo(utils.get_peer_id(group), ChatKind.SUPERGROUP, "Группа", 10, False, False)
    await repo.upsert_chat(chat, ChatMode.MENTIONS)

    await handle_new_message(
        client, svc, SELF_ID, new_event(group, message(11, types.PeerChannel(channel_id=555)))
    )

    assert client.participants_calls == []
    assert (chat.id, 11) in repo.messages


async def test_known_off_chat_is_skipped_without_requests() -> None:
    repo, client = FakeRepo(), FakeClient()
    chan = broadcast()
    chat = ChatInfo(utils.get_peer_id(chan), ChatKind.CHANNEL, "Канал", None, False, False)
    await repo.upsert_chat(chat, ChatMode.OFF)
    event = new_event(chan, message(12, types.PeerChannel(channel_id=777)))

    await handle_new_message(client, service(repo), SELF_ID, event)

    assert event.chat_requests == 0
    assert repo.messages == {}


async def test_excluded_service_chat_is_skipped_without_requests() -> None:
    repo, client = FakeRepo(), FakeClient()
    tg = user(777000)
    await repo.upsert_chat(
        ChatInfo(777000, ChatKind.PRIVATE, "Telegram", None, False, False), ChatMode.FULL
    )
    svc = ReaderService(repo, SELF_ID, max_group_size=50, excluded_ids={777000})
    event = new_event(tg, message(13, types.PeerUser(user_id=777000)))

    await handle_new_message(client, svc, SELF_ID, event)

    assert event.chat_requests == 0
    assert repo.messages == {}


# --- правки и удаления ---


async def test_edit_event_applies_edit() -> None:
    repo = FakeRepo()
    person = user()
    chat = ChatInfo(person.id, ChatKind.PRIVATE, "Аня", None, False, False)
    await repo.upsert_chat(chat, ChatMode.FULL)
    edited_at = datetime(2026, 11, 13, 13, 0, tzinfo=UTC)
    msg = message(20, types.PeerUser(user_id=7), text="новый", edit_date=edited_at)

    await handle_edit(service(repo), FakeEvent(message=msg, chat_id=person.id))

    assert repo.messages[(person.id, 20)].text == "новый"
    assert (person.id, 20) in repo.edited


async def test_edit_without_edit_date_is_ignored() -> None:
    # Реакции и смена кнопок приходят как MessageEdited без edit_date: это не правка,
    # и старое сообщение из-за них в базу не вставляем.
    repo = FakeRepo()
    await repo.upsert_chat(ChatInfo(7, ChatKind.PRIVATE, "Аня", None, False, False), ChatMode.FULL)
    msg = message(21, types.PeerUser(user_id=7), text="старое", edit_date=None)

    await handle_edit(service(repo), FakeEvent(message=msg, chat_id=7))

    assert repo.messages == {}
    assert repo.edited == set()


async def test_delete_event_passes_ids_and_chat() -> None:
    repo = FakeRepo()
    chat = ChatInfo(7, ChatKind.PRIVATE, "Аня", None, False, False)
    await repo.upsert_chat(chat, ChatMode.FULL)
    svc = service(repo)
    first = message(30, types.PeerUser(user_id=7), edit_date=NOW)
    await handle_edit(svc, FakeEvent(message=first, chat_id=7))

    await handle_delete(svc, FakeEvent(deleted_ids=[30, 31], chat_id=None))

    assert (7, 30) in repo.deleted


# --- FloodWait и ошибки в обработчиках ---


async def test_floodwait_in_handler_sleeps_with_margin_and_retries() -> None:
    sleeps, calls = Sleeps(), []

    async def call() -> None:
        calls.append(1)
        if len(calls) == 1:
            raise FloodWaitError(request=None, capture=10)

    await run_handler(call, "chat_id=1", margin=1.2, sleep=sleeps)

    assert len(calls) == 2
    assert sleeps.calls == [pytest.approx(17.0)]


async def test_second_floodwait_is_logged_and_dropped(caplog: pytest.LogCaptureFixture) -> None:
    sleeps = Sleeps()

    async def call() -> None:
        raise FloodWaitError(request=None, capture=3)

    await run_handler(call, "chat_id=1 message_id=2", margin=1.2, sleep=sleeps)

    assert len(sleeps.calls) == 1
    assert "chat_id=1 message_id=2" in caplog.text


async def test_handler_error_logs_type_without_text(caplog: pytest.LogCaptureFixture) -> None:
    async def call() -> None:
        raise ValueError(SECRET_TEXT)

    await run_handler(call, "chat_id=1", margin=1.2, sleep=Sleeps())

    assert "ValueError" in caplog.text
    assert SECRET_TEXT not in caplog.text


# --- история ---


async def test_history_fetch_returns_messages_with_people() -> None:
    person = user()
    m1 = message(5, types.PeerUser(user_id=7))
    m1._sender = person
    service_msg = types.MessageService(
        id=4, peer_id=types.PeerUser(user_id=7), date=NOW, action=types.MessageActionEmpty()
    )
    m2 = message(3, types.PeerUser(user_id=7))
    client = FakeClient(batches=[[m1, service_msg, m2]])
    chat = ChatInfo(7, ChatKind.PRIVATE, "Аня", None, False, False)

    result = await TelethonHistory(client, SELF_ID).fetch(chat, offset_id=6, limit=100)

    assert client.history_calls == [("input:7", 6, 100)]
    assert [m.message_id for m, _ in result] == [5, 3]
    assert result[0][1] is not None and result[0][1].id == 7
    assert result[1][1] is None
    assert all(m.chat_id == 7 for m, _ in result)


async def test_history_skips_batch_of_only_service_messages() -> None:
    def svc_msg(i: int) -> types.MessageService:
        return types.MessageService(
            id=i, peer_id=types.PeerUser(user_id=7), date=NOW, action=types.MessageActionEmpty()
        )

    client = FakeClient(batches=[[svc_msg(9), svc_msg(8)], [message(5, types.PeerUser(user_id=7))]])
    chat = ChatInfo(7, ChatKind.PRIVATE, "Аня", None, False, False)

    result = await TelethonHistory(client, SELF_ID).fetch(chat, offset_id=0, limit=2)

    assert [m.message_id for m, _ in result] == [5]
    assert [c[1] for c in client.history_calls] == [0, 8]


async def test_history_end_is_empty_list() -> None:
    client = FakeClient(batches=[[]])
    chat = ChatInfo(7, ChatKind.PRIVATE, "Аня", None, False, False)
    assert await TelethonHistory(client, SELF_ID).fetch(chat, offset_id=3, limit=100) == []


async def test_history_floodwait_becomes_floodwait() -> None:
    client = FakeClient(batches=[FloodWaitError(request=None, capture=42)])
    chat = ChatInfo(7, ChatKind.PRIVATE, "Аня", None, False, False)

    with pytest.raises(FloodWait) as exc:
        await TelethonHistory(client, SELF_ID).fetch(chat, offset_id=0, limit=100)

    assert exc.value.seconds == 42


# --- список чатов ---


@dataclass
class Dialog:
    entity: Any
    message: Any = None
    date: datetime | None = None


async def test_list_chats_makes_no_size_requests() -> None:
    small = megagroup(id=555, participants_count=None)
    client = FakeClient(
        size=8,
        dialogs=[
            Dialog(user(7)),
            Dialog(basic_chat()),
            Dialog(small),
            Dialog(broadcast()),
            Dialog(types.ChatForbidden(id=999, title="Закрыт")),
        ],
    )

    chats = [d.chat for d in await list_chats(client, SELF_ID, max_group_size=50)]

    assert [c.kind for c in chats] == [
        ChatKind.PRIVATE,
        ChatKind.GROUP,
        ChatKind.SUPERGROUP,
        ChatKind.CHANNEL,
    ]
    assert chats[1].participants == 12
    assert chats[2].participants is None
    assert client.participants_calls == []


async def test_list_chats_returns_top_message_and_date() -> None:
    top = message(42, types.PeerUser(user_id=7))
    client = FakeClient(dialogs=[Dialog(user(7), message=top, date=NOW), Dialog(user(8))])

    dialogs = await list_chats(client, SELF_ID, max_group_size=50)

    assert (dialogs[0].chat.id, dialogs[0].top_message_id, dialogs[0].last_date) == (7, 42, NOW)
    assert (dialogs[1].top_message_id, dialogs[1].last_date) == (None, None)


# --- новое после перезапуска ---


async def test_history_fetch_newer_goes_up_from_min_id() -> None:
    peer = types.PeerUser(user_id=7)
    client = FakeClient(batches=[[message(101, peer), message(102, peer)]])
    chat = ChatInfo(7, ChatKind.PRIVATE, "Аня", None, False, False)

    result = await TelethonHistory(client, SELF_ID).fetch_newer(chat, min_id=100, limit=50)

    assert client.newer_calls == [("input:7", 100, 50)]
    assert client.history_calls == []
    assert [m.message_id for m, _ in result] == [101, 102]


async def test_history_fetch_newer_skips_batch_of_only_service_messages() -> None:
    peer = types.PeerUser(user_id=7)

    def svc_msg(i: int) -> types.MessageService:
        return types.MessageService(id=i, peer_id=peer, date=NOW, action=types.MessageActionEmpty())

    client = FakeClient(batches=[[svc_msg(101), svc_msg(102)], [message(105, peer)]])
    chat = ChatInfo(7, ChatKind.PRIVATE, "Аня", None, False, False)

    result = await TelethonHistory(client, SELF_ID).fetch_newer(chat, min_id=100, limit=2)

    assert [m.message_id for m, _ in result] == [105]
    assert [c[1] for c in client.newer_calls] == [100, 102]


async def test_history_fetch_newer_floodwait_becomes_floodwait() -> None:
    client = FakeClient(batches=[FloodWaitError(request=None, capture=9)])
    chat = ChatInfo(7, ChatKind.PRIVATE, "Аня", None, False, False)

    with pytest.raises(FloodWait) as exc:
        await TelethonHistory(client, SELF_ID).fetch_newer(chat, min_id=1, limit=100)

    assert exc.value.seconds == 9


# --- размеры групп в фоне ---


def group(id: int, participants: int | None = None) -> ChatInfo:
    return ChatInfo(id, ChatKind.SUPERGROUP, "Группа", participants, False, False)


@dataclass
class SizeClient(FakeClient):
    """get_participants отвечает по очереди для каждого чата: число или исключение.

    Перед каждым ответом запоминает, какие чаты уже сохранены в repo.
    """

    answers: dict[int, list[int | Exception]] = field(default_factory=dict)
    repo: FakeRepo | None = None
    saved_before_call: list[dict[int, int | None]] = field(default_factory=list)

    async def get_participants(self, entity: Any, limit: int) -> Participants:
        assert limit == 0
        self.participants_calls.append(entity)
        if self.repo is not None:
            self.saved_before_call.append(
                {cid: c.participants for cid, (c, _) in self.repo.chats.items()}
            )
        answer = self.answers[int(str(entity).removeprefix("input:"))].pop(0)
        if isinstance(answer, Exception):
            raise answer
        return Participants(answer)


def flood(seconds: int) -> FloodWaitError:
    return FloodWaitError(request=None, capture=seconds)


async def fill(
    client: SizeClient,
    repo: FakeRepo,
    chats: list[ChatInfo],
    known: dict[int, int | None] | None = None,
    sleeps: Sleeps | None = None,
    pause: float = 3.0,
) -> list[ChatInfo]:
    return await fill_group_sizes(
        client,
        service(repo),
        chats,
        known or {},
        floodwait_margin=1.2,
        pause=pause,
        sleep=sleeps or Sleeps(),
    )


async def test_fill_group_sizes_saves_each_chat_immediately() -> None:
    repo = FakeRepo()
    client = SizeClient(answers={-1: [5], -2: [7], -3: [9]}, repo=repo)
    chats = [group(-1), group(-2), group(-3)]

    result = await fill(client, repo, chats)

    assert client.participants_calls == ["input:-1", "input:-2", "input:-3"]
    # до запроса второй группы первая уже в базе, с размером и режимом mentions
    assert client.saved_before_call[1] == {-1: 5}
    assert repo.chats[-1][1] is ChatMode.MENTIONS
    assert [c.participants for c in result] == [5, 7, 9]


async def test_fill_group_sizes_skips_known() -> None:
    repo = FakeRepo()
    client = SizeClient(answers={-2: [7]})
    user_chat = ChatInfo(7, ChatKind.PRIVATE, "Аня", None, False, False)
    chats = [user_chat, group(-1), group(-2)]

    result = await fill(client, repo, chats, known={-1: 12, -2: None})

    assert client.participants_calls == ["input:-2"]
    assert result[0] is user_chat
    assert [c.participants for c in result[1:]] == [12, 7]


async def test_fill_group_sizes_skips_channels_and_groups_with_size() -> None:
    repo = FakeRepo()
    client = SizeClient()
    channel = ChatInfo(-100777, ChatKind.CHANNEL, "Канал", None, False, False)
    chats = [channel, group(-1, participants=30)]

    result = await fill(client, repo, chats)

    assert client.participants_calls == []
    assert result == chats


async def test_fill_group_sizes_waits_on_floodwait_and_retries_same_chat() -> None:
    repo, sleeps = FakeRepo(), Sleeps()
    client = SizeClient(answers={-1: [flood(28), 5], -2: [7]})

    result = await fill(client, repo, [group(-1), group(-2)], sleeps=sleeps, pause=3.0)

    assert client.participants_calls == ["input:-1", "input:-1", "input:-2"]
    assert sleeps.calls == [pytest.approx(28 * 1.2 + 5), 3.0]
    assert repo.chats[-1][0].participants == 5
    assert repo.chats[-2][0].participants == 7
    assert [c.participants for c in result] == [5, 7]


async def test_fill_group_sizes_gives_up_after_10_floodwaits(
    caplog: pytest.LogCaptureFixture,
) -> None:
    repo, sleeps = FakeRepo(), Sleeps()
    always: list[int | Exception] = [flood(1) for _ in range(11)]
    client = SizeClient(answers={-1: always, -2: [7]})

    result = await fill(client, repo, [group(-1), group(-2)], sleeps=sleeps, pause=3.0)

    # первый запрос и 10 повторов; после каждого FloodWait ждём, в том числе после последнего
    assert client.participants_calls == ["input:-1"] * 11 + ["input:-2"]
    assert sleeps.calls == [pytest.approx(6.2)] * 11 + [3.0]
    assert -1 not in repo.chats
    assert [c.participants for c in result] == [None, 7]
    assert "chat_id=-1" in caplog.text


async def test_fill_group_sizes_pauses_between_requests() -> None:
    repo, sleeps = FakeRepo(), Sleeps()
    client = SizeClient(answers={-1: [5], -2: [7]})

    await fill(client, repo, [group(-1), group(-2)], sleeps=sleeps, pause=3.0)

    assert sleeps.calls == [3.0]


async def test_fill_group_sizes_logs_error_type_and_goes_on(
    caplog: pytest.LogCaptureFixture,
) -> None:
    repo = FakeRepo()
    client = SizeClient(answers={-1: [ValueError(SECRET_TEXT)], -2: [7]})

    result = await fill(client, repo, [group(-1), group(-2)])

    assert [c.participants for c in result] == [None, 7]
    assert "chat_id=-1" in caplog.text
    assert "ValueError" in caplog.text
    assert SECRET_TEXT not in caplog.text


# --- старт: FloodWait не роняет процесс ---


async def test_retry_floodwait_retries_until_success() -> None:
    sleeps, calls = Sleeps(), []

    async def call() -> str:
        calls.append(1)
        if len(calls) < 3:
            raise flood(5)
        return "ok"

    assert await retry_floodwait(call, margin=1.2, attempts=5, sleep=sleeps) == "ok"
    assert sleeps.calls == [pytest.approx(11.0)] * 2


async def test_retry_floodwait_gives_up_after_attempts() -> None:
    sleeps, calls = Sleeps(), []

    async def call() -> None:
        calls.append(1)
        raise flood(5)

    with pytest.raises(FloodWaitError):
        await retry_floodwait(call, margin=1.2, attempts=5, sleep=sleeps)
    assert len(calls) == 5
    assert len(sleeps.calls) == 4  # пятый FloodWait пережидает run() перед выходом


@dataclass
class FloodingDialogs(FakeClient):
    """iter_dialogs: первые `floods` раз — FloodWait."""

    floods: int = 1

    async def iter_dialogs(self) -> AsyncIterator[Any]:
        if self.floods:
            self.floods -= 1
            raise flood(5)
        for d in self.dialogs:
            yield d


async def test_main_retries_floodwait_on_start() -> None:
    repo, sleeps = FakeRepo(), Sleeps()
    client = FloodingDialogs(dialogs=[Dialog(user(7)), Dialog(megagroup(555))])

    chats = await load_chats(
        client, service(repo), repo, SELF_ID, max_group_size=50, floodwait_margin=1.2, sleep=sleeps
    )

    assert sleeps.calls == [pytest.approx(11.0)]
    assert [d.chat.id for d in chats] == [7, utils.get_peer_id(megagroup(555))]
    assert repo.chats[7][1] is ChatMode.FULL
    # размер группы пока неизвестен: временно off, в Telegram за размером не ходили
    assert repo.chats[chats[1].chat.id][1] is ChatMode.OFF
    assert client.participants_calls == []


async def test_start_keeps_known_group_sizes() -> None:
    repo = FakeRepo()
    gid = utils.get_peer_id(megagroup(555))
    await repo.upsert_chat(group(gid, participants=12), ChatMode.MENTIONS)
    client = FloodingDialogs(floods=0, dialogs=[Dialog(megagroup(555))])

    chats = await load_chats(
        client, service(repo), repo, SELF_ID, max_group_size=50, floodwait_margin=1.2
    )

    assert chats[0].chat.participants == 12
    assert repo.chats[gid][0].participants == 12
    assert repo.chats[gid][1] is ChatMode.MENTIONS


async def test_list_chats_lets_telethon_wait_floodwait_while_paging() -> None:
    # GetDialogs упирается в FloodWait после ~500 диалогов. Если бросать ошибку, повтор
    # начинает список с первой страницы и снова упирается в лимит — вечный цикл.
    # Поэтому на время списка Telethon сам ждёт FloodWait и продолжает с той же страницы.
    seen: list[int] = []

    class Paging(FakeClient):
        async def iter_dialogs(self) -> AsyncIterator[Any]:
            seen.append(self.flood_sleep_threshold)
            yield Dialog(user(7))

    client = Paging(size=8, dialogs=[])
    client.flood_sleep_threshold = 0
    await list_chats(client, SELF_ID, max_group_size=50)
    assert seen == [DIALOGS_FLOOD_SLEEP]
    assert client.flood_sleep_threshold == 0  # после списка — снова ждём сами


async def test_list_chats_restores_threshold_on_error() -> None:
    class Broken(FakeClient):
        async def iter_dialogs(self) -> AsyncIterator[Any]:
            raise RuntimeError("x")
            yield  # pragma: no cover

    client = Broken(size=8, dialogs=[])
    client.flood_sleep_threshold = 0
    with pytest.raises(RuntimeError):
        await list_chats(client, SELF_ID, max_group_size=50)
    assert client.flood_sleep_threshold == 0


# --- папка клиентских чатов ---


def folder(id: int, title: Any) -> types.DialogFilter:
    return types.DialogFilter(
        id=id, title=title, pinned_peers=[], include_peers=[], exclude_peers=[]
    )


@dataclass
class FolderClient:
    filters: list[Any]
    dialogs: list[Any] = field(default_factory=list)
    filter_floods: int = 0
    dialog_floods: int = 0
    folder_calls: list[int] = field(default_factory=list)

    async def __call__(self, request: Any) -> Any:
        assert isinstance(request, functions.messages.GetDialogFiltersRequest)
        if self.filter_floods:
            self.filter_floods -= 1
            raise flood(5)
        return types.messages.DialogFilters(filters=self.filters)

    async def iter_dialogs(self, *, folder: int) -> AsyncIterator[Any]:
        self.folder_calls.append(folder)
        if self.dialog_floods:
            self.dialog_floods -= 1
            raise flood(5)
        for dialog in self.dialogs:
            yield dialog


async def test_client_folder_uses_exact_dialogs_and_only_groups() -> None:
    title = types.TextWithEntities(text="  проект - КЛИЕНТЫ  ", entities=[])
    client = FolderClient(
        filters=[folder(7, "Другая"), folder(11, title)],
        dialogs=[
            Dialog(user(7)),
            Dialog(basic_chat(321)),
            Dialog(megagroup(555)),
            Dialog(broadcast(777)),
            Dialog(types.ChatForbidden(id=999, title="Закрыт")),
        ],
    )

    result = await client_folder_chat_ids(client, "Проект - клиенты")

    assert result == {utils.get_peer_id(basic_chat(321)), utils.get_peer_id(megagroup(555))}
    assert client.folder_calls == [11]


@pytest.mark.parametrize("filters", [[], [folder(7, "Другая")]])
async def test_client_folder_missing_or_empty_is_empty(filters: list[Any]) -> None:
    client = FolderClient(filters=filters)
    assert await client_folder_chat_ids(client, "Проект - клиенты") == set()
    assert client.folder_calls == []

    client = FolderClient(filters=[folder(7, "Проект - клиенты")])
    assert await client_folder_chat_ids(client, "Проект - клиенты") == set()
    assert client.folder_calls == [7]


async def test_client_folder_duplicate_names_are_rejected() -> None:
    client = FolderClient(
        filters=[folder(7, "Проект - клиенты"), folder(8, " проект - КЛИЕНТЫ ")],
        dialogs=[Dialog(basic_chat())],
    )
    with pytest.raises(ValueError, match="одинаков"):
        await client_folder_chat_ids(client, "Проект - клиенты")
    assert client.folder_calls == []


@pytest.mark.parametrize("where", ["filters", "dialogs"])
async def test_client_folder_retries_floodwait(where: str) -> None:
    sleeps = Sleeps()
    client = FolderClient(
        filters=[folder(7, "Проект - клиенты")],
        dialogs=[Dialog(basic_chat())],
        filter_floods=int(where == "filters"),
        dialog_floods=int(where == "dialogs"),
    )

    assert await client_folder_chat_ids(client, "Проект - клиенты", margin=1.2, sleep=sleeps) == {
        utils.get_peer_id(basic_chat())
    }
    assert sleeps.calls == [pytest.approx(11.0)]


@pytest.mark.parametrize("where", ["filters_request", "filters_parse", "dialogs"])
async def test_client_folder_error_has_safe_stage(where: str) -> None:
    class BrokenFolderClient(FolderClient):
        async def __call__(self, request: Any) -> list[Any]:
            if where == "filters_request":
                raise TypeError(SECRET_TEXT)
            if where == "filters_parse":
                return [folder(7, types.TextWithEntities(text=123, entities=[]))]  # type: ignore[arg-type]
            return await super().__call__(request)

        async def iter_dialogs(self, *, folder: int) -> AsyncIterator[Any]:
            if where == "dialogs":
                raise TypeError(SECRET_TEXT)
            async for dialog in super().iter_dialogs(folder=folder):
                yield dialog

    client = BrokenFolderClient(filters=[folder(7, "Проект - клиенты")])
    with pytest.raises(FolderReadError) as exc:
        await client_folder_chat_ids(client, "Проект - клиенты")
    assert exc.value.stage == where
    assert SECRET_TEXT not in str(exc.value)
