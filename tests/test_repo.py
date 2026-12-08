from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from diane.reader.types import ChatInfo, ChatKind, ChatMode, MessageInfo, PersonInfo
from diane.storage.repo import Repo

pytestmark = pytest.mark.db

T0 = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)


def chat(chat_id: int = -1001, kind: ChatKind = ChatKind.SUPERGROUP) -> ChatInfo:
    return ChatInfo(
        id=chat_id, kind=kind, title="Тест", participants=5, is_bot=False, is_self=False
    )


def msg(
    message_id: int = 1, chat_id: int = -1001, text_: str = "привет", **kw: object
) -> MessageInfo:
    base = {
        "chat_id": chat_id,
        "message_id": message_id,
        "sender_id": 10,
        "date": T0,
        "text": text_,
        "reply_to": None,
        "is_outgoing": False,
        "media_type": None,
        "media_meta": {},
    }
    return MessageInfo(**{**base, **kw})  # type: ignore[arg-type]


async def _sql(repo: Repo, query: str, **params: object) -> list[tuple[object, ...]]:
    async with repo._sf() as s:  # noqa: SLF001
        result = await s.execute(text(query), params)
        rows = [tuple(r) for r in result.all()] if result.returns_rows else []
        await s.commit()
    return rows


async def test_save_message_twice_is_noop(repo: Repo) -> None:
    await repo.upsert_chat(chat(), ChatMode.FULL)
    m = msg()
    assert await repo.save_message(m)
    assert not await repo.save_message(m)


async def test_upsert_chat_keeps_manual_mode(repo: Repo) -> None:
    await repo.upsert_chat(chat(), ChatMode.FULL)
    await _sql(repo, "UPDATE chats SET mode_manual = true")
    assert await repo.upsert_chat(chat(), ChatMode.OFF) == ChatMode.FULL
    assert await repo.get_chat_mode(-1001) == ChatMode.FULL


async def test_upsert_chat_changes_mode_when_not_manual(repo: Repo) -> None:
    await repo.upsert_chat(chat(), ChatMode.FULL)
    assert await repo.upsert_chat(chat(), ChatMode.OFF) == ChatMode.OFF
    assert await repo.get_chat_mode(-1001) == ChatMode.OFF
    assert await repo.get_chat_mode(999) is None


async def test_sync_client_chats_adds_removes_and_keeps_modes(repo: Repo) -> None:
    await repo.upsert_chat(chat(-1001), ChatMode.MENTIONS)
    await repo.upsert_chat(chat(-1002), ChatMode.OFF)
    await repo.upsert_chat(chat(100, ChatKind.PRIVATE), ChatMode.FULL)
    await _sql(repo, "UPDATE chats SET mode_manual = true WHERE id = -1001")

    assert await _sql(repo, "SELECT is_client FROM chats WHERE id = -1001") == [(False,)]
    assert await repo.sync_client_chats({-1001, 100}) == (1, 0)
    assert await repo.sync_client_chats({-1002}) == (1, 1)
    assert await repo.sync_client_chats({-1002}) == (0, 0)

    rows = await _sql(
        repo,
        "SELECT id, is_client, mode, mode_manual FROM chats ORDER BY id",
    )
    assert rows == [
        (-1002, True, "off", False),
        (-1001, False, "mentions", True),
        (100, False, "full", False),
    ]


async def test_upsert_person_keeps_label(repo: Repo) -> None:
    p = PersonInfo(id=10, first_name="Аня", last_name=None, username="anya", is_bot=False)
    await repo.upsert_person(p)
    await _sql(repo, "UPDATE people SET label = 'important'")
    await repo.upsert_person(
        PersonInfo(id=10, first_name="Анна", last_name=None, username=None, is_bot=False)
    )
    rows = await _sql(repo, "SELECT first_name, username, label FROM people")
    assert rows == [("Анна", None, "important")]


async def test_edit_keeps_old_text(repo: Repo) -> None:
    await repo.upsert_chat(chat(), ChatMode.FULL)
    await repo.save_message(msg(text_="a"))
    edited_at = T0 + timedelta(minutes=1)
    await repo.apply_edit(msg(text_="b"), edited_at)
    assert await _sql(repo, "SELECT text, edited FROM messages") == [("b", True)]
    assert await _sql(repo, "SELECT old_text, edited_at FROM message_edits") == [("a", edited_at)]


async def test_edit_with_same_text_writes_no_history(repo: Repo) -> None:
    await repo.upsert_chat(chat(), ChatMode.FULL)
    await repo.save_message(msg(text_="a"))
    await repo.apply_edit(msg(text_="a"), T0)
    assert await _sql(repo, "SELECT 1 FROM message_edits") == []
    # текст тот же (реакция, кнопки) — сообщение не помечаем изменённым
    assert await _sql(repo, "SELECT edited FROM messages") == [(False,)]


async def test_edit_of_unknown_message_inserts_it(repo: Repo) -> None:
    await repo.upsert_chat(chat(), ChatMode.FULL)
    await repo.apply_edit(msg(text_="b"), T0)
    assert await _sql(repo, "SELECT text, edited FROM messages") == [("b", True)]
    assert await _sql(repo, "SELECT 1 FROM message_edits") == []


async def test_mark_deleted_by_chat(repo: Repo) -> None:
    await repo.upsert_chat(chat(), ChatMode.FULL)
    await repo.save_message(msg(1))
    await repo.save_message(msg(2))
    assert await repo.mark_deleted([1, 99], -1001, T0) == 1
    rows = await _sql(repo, "SELECT message_id, deleted, deleted_at FROM messages ORDER BY 1")
    assert rows == [(1, True, T0), (2, False, None)]


async def test_mark_deleted_without_chat_skips_supergroups(repo: Repo) -> None:
    await repo.upsert_chat(chat(100, ChatKind.PRIVATE), ChatMode.FULL)
    await repo.upsert_chat(chat(-1001, ChatKind.SUPERGROUP), ChatMode.FULL)
    await repo.save_message(msg(7, chat_id=100))
    await repo.save_message(msg(7, chat_id=-1001))
    assert await repo.mark_deleted([7], None, T0) == 1
    rows = await _sql(repo, "SELECT chat_id, deleted FROM messages ORDER BY chat_id")
    assert rows == [(-1001, False), (100, True)]


async def test_backfill_state_roundtrip(repo: Repo) -> None:
    await repo.upsert_chat(chat(), ChatMode.FULL)
    assert await repo.get_backfill_state(-1001) is None
    await repo.save_backfill_state(-1001, 40, False, 100)
    await repo.save_backfill_state(-1001, 40, False, 100)
    state = await repo.get_backfill_state(-1001)
    assert state is not None
    assert (state.chat_id, state.oldest_message_id, state.done, state.messages) == (
        -1001,
        40,
        False,
        200,
    )


async def test_russian_search_uses_stemming(repo: Repo) -> None:
    await repo.upsert_chat(chat(), ChatMode.FULL)
    await repo.save_message(msg(1, text_="я обещал прислать"))
    await repo.save_message(msg(2, text_="погода хорошая"))
    assert await repo.search("обещаю") == [(-1001, 1)]


async def test_repo_known_chat_sizes(repo: Repo) -> None:
    await repo.upsert_chat(chat(-1001), ChatMode.MENTIONS)
    unknown = ChatInfo(-1002, ChatKind.SUPERGROUP, "Тест", None, False, False)
    await repo.upsert_chat(unknown, ChatMode.OFF)

    assert await repo.known_chat_sizes() == {-1001: 5, -1002: None}


async def test_max_message_ids_per_chat(repo: Repo) -> None:
    await repo.upsert_chat(chat(-1001), ChatMode.FULL)
    await repo.upsert_chat(chat(100, ChatKind.PRIVATE), ChatMode.FULL)
    await repo.upsert_chat(chat(-1002), ChatMode.FULL)  # без сообщений — нет в ответе
    for i in (3, 9, 5):
        await repo.save_message(msg(i, chat_id=-1001))
    await repo.save_message(msg(40, chat_id=100))

    assert await repo.max_message_ids() == {-1001: 9, 100: 40}


async def test_save_meta_dedup(repo: Repo) -> None:
    await repo.upsert_chat(chat(500, ChatKind.PRIVATE), ChatMode.FULL)
    rows = [(500, 1, T0, True), (500, 2, T0, False)]
    assert await repo.save_meta(rows) == 2
    assert await repo.save_meta(rows) == 0
    await repo.save_meta_state(500, 1, False, 2)
    await repo.save_meta_state(500, 1, True, 0)
    state = await repo.get_meta_state(500)
    assert state is not None and state.done and state.messages == 2
