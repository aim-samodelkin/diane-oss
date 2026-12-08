"""Помощники db-тестов этапа 4: чаты, сообщения, эпизоды и пункты на настоящей базе."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import text

from diane.processing.types import AnalysisRecord, MsgRef, NewItem, Segment
from diane.reader.types import ChatInfo, ChatKind, ChatMode, MessageInfo
from diane.storage.processing import ProcessingRepo
from diane.storage.repo import Repo

NOW = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)
GAP = timedelta(minutes=60)


async def chat(
    repo: Repo,
    chat_id: int = -1001,
    mode: ChatMode = ChatMode.FULL,
    kind: ChatKind = ChatKind.GROUP,
    title: str = "Тест",
) -> None:
    await repo.upsert_chat(
        ChatInfo(id=chat_id, kind=kind, title=title, participants=4, is_bot=False, is_self=False),
        mode,
    )


async def msg(
    repo: Repo,
    message_id: int,
    date_: datetime,
    chat_id: int = -1001,
    text_: str = "привет",
    sender_id: int | None = 10,
    outgoing: bool = False,
) -> None:
    await repo.save_message(
        MessageInfo(
            chat_id=chat_id,
            message_id=message_id,
            sender_id=sender_id,
            date=date_,
            text=text_,
            reply_to=None,
            is_outgoing=outgoing,
            media_type=None,
            media_meta={},
        )
    )


async def sql(repo: Repo, query: str, **params: object) -> list[tuple[object, ...]]:
    async with repo._sf() as s:  # noqa: SLF001
        result = await s.execute(text(query), params)
        rows = [tuple(r) for r in result.all()] if result.returns_rows else []
        await s.commit()
    return rows


async def episode(
    repo: Repo, prepo: ProcessingRepo, message_id: int, end_at: datetime, chat_id: int = -1001
) -> int:
    """Закрытый эпизод из одного сообщения."""
    await msg(repo, message_id, end_at, chat_id=chat_id)
    refs: list[MsgRef] = await prepo.unassigned_messages(chat_id)
    await prepo.apply_segments(
        chat_id, [Segment(episode_id=None, parent_id=None, messages=refs[-1:])], NOW, GAP
    )
    rows = await sql(
        repo,
        "SELECT episode_id FROM messages WHERE chat_id = :c AND message_id = :m",
        c=chat_id,
        m=message_id,
    )
    return int(rows[0][0])  # type: ignore[call-overload]


def rec(importance: int = 2, summary: str = "итог") -> AnalysisRecord:
    return AnalysisRecord(
        summary=summary,
        topics=["т"],
        entities=[],
        importance=importance,
        importance_model=importance,
        importance_reason="потому",
        model="m",
        prompt_version="abc123abc123",
        cost_usd=Decimal("0.001"),
    )


def new_item(key: str = "k", type_: str = "promise_mine", due: date | None = None) -> NewItem:
    return NewItem(
        type=type_,
        text=f"пункт {key}",
        person_id=None,
        source_message_id=None,
        due_date=due,
        due_text=None,
        dedup_key=key,
    )


async def item(
    repo: Repo,
    prepo: ProcessingRepo,
    message_id: int,
    key: str = "k",
    type_: str = "promise_mine",
    chat_id: int = -1001,
    due: date | None = None,
    end_at: datetime | None = None,
) -> int:
    """Разобранный эпизод с одним пунктом. Возвращает id пункта."""
    ep = await episode(repo, prepo, message_id, end_at or NOW - timedelta(hours=3), chat_id)
    await prepo.save_analysis(ep, rec(), [new_item(key, type_, due)], [], [], 1)
    rows = await sql(repo, "SELECT id FROM items WHERE episode_id = :e", e=ep)
    return int(rows[0][0])  # type: ignore[call-overload]


async def episode_of(repo: Repo, prepo: ProcessingRepo, chat_id: int) -> int:
    """Закрытый эпизод из всех ещё не склеенных сообщений чата."""
    refs: list[MsgRef] = await prepo.unassigned_messages(chat_id)
    await prepo.apply_segments(
        chat_id, [Segment(episode_id=None, parent_id=None, messages=refs)], NOW, GAP
    )
    rows = await sql(
        repo,
        "SELECT episode_id FROM messages WHERE chat_id = :c AND message_id = :m",
        c=chat_id,
        m=refs[0].message_id,
    )
    return int(rows[0][0])  # type: ignore[call-overload]
