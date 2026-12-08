import logging
from datetime import UTC, datetime

from fakes import FakeRepo

from diane.reader.service import ReaderService
from diane.reader.types import ChatInfo, ChatKind, ChatMode, MessageInfo, PersonInfo

SELF_ID = 1
NOW = datetime(2026, 11, 13, 12, 0, tzinfo=UTC)


def make_chat(kind: ChatKind, participants: int | None, chat_id: int = 100) -> ChatInfo:
    return ChatInfo(
        id=chat_id, kind=kind, title="Тест", participants=participants, is_bot=False, is_self=False
    )


def make_msg(
    chat_id: int = 100,
    message_id: int = 1,
    text: str = "привет",
    sender_id: int | None = 5,
    is_outgoing: bool = False,
) -> MessageInfo:
    return MessageInfo(
        chat_id=chat_id,
        message_id=message_id,
        sender_id=sender_id,
        date=NOW,
        text=text,
        reply_to=None,
        is_outgoing=is_outgoing,
        media_type=None,
        media_meta={},
    )


SENDER = PersonInfo(id=5, first_name="Аня", last_name=None, username=None, is_bot=False)


def make_service(repo: FakeRepo) -> ReaderService:
    return ReaderService(repo, self_id=SELF_ID, max_group_size=50)


async def test_unknown_chat_is_classified_and_stored() -> None:
    repo = FakeRepo()
    service = make_service(repo)
    chat = make_chat(ChatKind.GROUP, 10)
    assert await service.on_new_message(chat, SENDER, make_msg()) is True
    assert repo.chats[100][1] is ChatMode.MENTIONS
    assert (100, 1) in repo.messages
    assert 5 in repo.people
    assert await service.known_mode(100) is ChatMode.MENTIONS


async def test_known_chat_mode_comes_from_repo() -> None:
    repo = FakeRepo()
    chat = make_chat(ChatKind.PRIVATE, None)
    await repo.upsert_chat(chat, ChatMode.OFF)  # режим выставлен вручную
    service = make_service(repo)
    assert await service.on_new_message(chat, SENDER, make_msg()) is False
    assert repo.messages == {}


async def test_off_chat_message_not_stored() -> None:
    repo = FakeRepo()
    service = make_service(repo)
    assert (
        await service.on_new_message(make_chat(ChatKind.CHANNEL, 1000), None, make_msg()) is False
    )
    assert repo.messages == {}
    assert repo.people == {}
    assert await service.known_mode(100) is ChatMode.OFF


async def test_outgoing_gets_self_id() -> None:
    repo = FakeRepo()
    service = make_service(repo)
    msg = make_msg(sender_id=None, is_outgoing=True)
    assert await service.on_new_message(make_chat(ChatKind.PRIVATE, None), None, msg) is True
    assert repo.messages[(100, 1)].sender_id == SELF_ID


async def test_duplicate_message_returns_false() -> None:
    repo = FakeRepo()
    service = make_service(repo)
    chat = make_chat(ChatKind.PRIVATE, None)
    assert await service.on_new_message(chat, SENDER, make_msg()) is True
    assert await service.on_new_message(chat, SENDER, make_msg()) is False


async def test_sync_chat_classifies_and_caches_mode() -> None:
    repo = FakeRepo()
    service = make_service(repo)
    assert await service.sync_chat(make_chat(ChatKind.SUPERGROUP, 10)) is ChatMode.MENTIONS
    assert repo.chats[100][1] is ChatMode.MENTIONS
    repo.chats.clear()  # дальше режим берётся из кэша сервиса
    assert await service.known_mode(100) is ChatMode.MENTIONS


async def test_sync_chat_keeps_manual_mode() -> None:
    repo = FakeRepo()
    chat = make_chat(ChatKind.PRIVATE, None)
    await repo.upsert_chat(chat, ChatMode.OFF)
    repo.manual_modes.add(chat.id)
    assert await make_service(repo).sync_chat(chat) is ChatMode.OFF


async def test_known_mode_unknown_chat_is_none() -> None:
    assert await make_service(FakeRepo()).known_mode(999) is None


async def test_edit_in_tracked_chat_applied() -> None:
    repo = FakeRepo()
    service = make_service(repo)
    chat = make_chat(ChatKind.PRIVATE, None)
    await service.on_new_message(chat, SENDER, make_msg(text="старый"))
    await service.on_edit(chat.id, make_msg(text="новый"), NOW)
    assert repo.messages[(100, 1)].text == "новый"
    assert repo.edits == [(100, 1, "старый", NOW)]


async def test_edit_with_same_text_is_not_marked_edited() -> None:
    repo = FakeRepo()
    service = make_service(repo)
    chat = make_chat(ChatKind.PRIVATE, None)
    await service.on_new_message(chat, SENDER, make_msg(text="тот же"))
    await service.on_edit(chat.id, make_msg(text="тот же"), NOW)
    assert repo.edited == set()
    assert repo.edits == []


async def test_edit_in_off_chat_ignored() -> None:
    repo = FakeRepo()
    service = make_service(repo)
    await service.on_new_message(make_chat(ChatKind.CHANNEL, 1000), None, make_msg())
    await service.on_edit(100, make_msg(text="новый"), NOW)
    assert repo.messages == {}
    assert repo.edited == set()


async def test_edit_in_unknown_chat_ignored() -> None:
    repo = FakeRepo()
    await make_service(repo).on_edit(777, make_msg(chat_id=777), NOW)
    assert repo.messages == {}


async def test_delete_marks_messages() -> None:
    repo = FakeRepo()
    service = make_service(repo)
    chat = make_chat(ChatKind.PRIVATE, None)
    await service.on_new_message(chat, SENDER, make_msg(message_id=1))
    await service.on_new_message(chat, SENDER, make_msg(message_id=2))
    assert await service.on_delete([1, 2, 3], 100, NOW) == 2
    assert set(repo.deleted) == {(100, 1), (100, 2)}


async def test_message_text_never_logged(caplog) -> None:  # type: ignore[no-untyped-def]
    caplog.set_level(logging.DEBUG)
    repo = FakeRepo()
    service = make_service(repo)
    chat = make_chat(ChatKind.PRIVATE, None)
    await service.on_new_message(chat, SENDER, make_msg(text="SECRET_TEXT_42"))
    await service.on_edit(chat.id, make_msg(text="SECRET_EDIT_43"), NOW)
    assert "SECRET_TEXT_42" not in caplog.text
    assert "SECRET_EDIT_43" not in caplog.text


async def test_excluded_chat_is_off_even_if_stored_as_full() -> None:
    # В базе с прошлых запусков 777000 записан как full; исключение важнее записи.
    repo = FakeRepo()
    service_chat = make_chat(ChatKind.PRIVATE, None, chat_id=777000)
    await repo.upsert_chat(service_chat, ChatMode.FULL)
    svc = ReaderService(repo, SELF_ID, 50, excluded_ids={777000})

    assert await svc.known_mode(777000) is ChatMode.OFF
    assert not await svc.on_new_message(service_chat, SENDER, make_msg(chat_id=777000))
    assert repo.messages == {}
    assert await svc.sync_chat(service_chat) is ChatMode.OFF
    assert repo.chats[777000][1] is ChatMode.OFF
