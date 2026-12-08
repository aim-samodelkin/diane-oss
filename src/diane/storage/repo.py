"""Repo: запись и чтение чатов, людей и сообщений. Тексты сообщений в логи не пишем."""

from dataclasses import dataclass
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from diane.reader.types import ChatInfo, ChatKind, ChatMode, MessageInfo, PersonInfo
from diane.storage.models import BackfillState as BackfillStateRow
from diane.storage.models import Chat, Message, MessageEdit, MessageMeta, Person
from diane.storage.models import MetaBackfillState as MetaStateRow
from diane.storage.ops import upsert_heartbeat


@dataclass(frozen=True)
class BackfillState:
    chat_id: int
    oldest_message_id: int | None
    done: bool
    messages: int


# (chat_id, message_id, date, is_outgoing) — строка счётчиков личного чата, без текста
MetaRow = tuple[int, int, datetime, bool]
_StateTable = type[BackfillStateRow] | type[MetaStateRow]


def _message_values(m: MessageInfo) -> dict[str, object]:
    return {
        "chat_id": m.chat_id,
        "message_id": m.message_id,
        "sender_id": m.sender_id,
        "date": m.date,
        "text": m.text,
        "reply_to": m.reply_to,
        "is_outgoing": m.is_outgoing,
        "media_type": m.media_type,
        "media_meta": m.media_meta,
    }


class Repo:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def upsert_chat(self, chat: ChatInfo, mode: ChatMode) -> ChatMode:
        """Создаёт или обновляет чат. Если режим выставлен вручную, он не меняется."""
        ins = insert(Chat).values(
            id=chat.id,
            kind=chat.kind.value,
            title=chat.title,
            participants=chat.participants,
            is_bot=chat.is_bot,
            mode=mode.value,
        )
        stmt = ins.on_conflict_do_update(
            index_elements=[Chat.id],
            set_={
                "kind": ins.excluded.kind,
                "title": ins.excluded.title,
                "participants": ins.excluded.participants,
                "is_bot": ins.excluded.is_bot,
                "mode": sa.case((Chat.mode_manual, Chat.mode), else_=ins.excluded.mode),
                "updated_at": sa.func.now(),
            },
        ).returning(Chat.mode)
        async with self._sf() as s, s.begin():
            return ChatMode((await s.execute(stmt)).scalar_one())

    async def sync_client_chats(self, chat_ids: set[int]) -> tuple[int, int]:
        """Заменяет набор клиентских групп одной транзакцией. Режимы чатов не меняет."""
        groups = Chat.kind.in_([ChatKind.GROUP.value, ChatKind.SUPERGROUP.value])
        async with self._sf() as s, s.begin():
            added = await s.execute(
                sa.update(Chat)
                .where(groups, Chat.id.in_(chat_ids), Chat.is_client.is_(False))
                .values(is_client=True)
            )
            removed = await s.execute(
                sa.update(Chat)
                .where(groups, Chat.is_client.is_(True), Chat.id.not_in(chat_ids))
                .values(is_client=False)
            )
        return int(added.rowcount), int(removed.rowcount)  # type: ignore[attr-defined]

    async def get_chat_mode(self, chat_id: int) -> ChatMode | None:
        async with self._sf() as s:
            value = (await s.execute(sa.select(Chat.mode).where(Chat.id == chat_id))).scalar()
        return None if value is None else ChatMode(value)

    async def beat(self, name: str, now: datetime) -> None:
        """heartbeat процесса (reader пишет, пока клиент подключён)."""
        await upsert_heartbeat(self._sf, name, now)

    async def modes_changed_since(self, t: datetime) -> dict[int, ChatMode]:
        """Ручные режимы чатов, изменённые после `t` (владелец переключил в боте)."""
        stmt = sa.select(Chat.id, Chat.mode).where(Chat.mode_manual, Chat.updated_at > t)
        async with self._sf() as s:
            return {int(cid): ChatMode(mode) for cid, mode in await s.execute(stmt)}

    async def known_chat_sizes(self) -> dict[int, int | None]:
        """Размеры всех чатов из базы: id -> participants (None — размер неизвестен)."""
        async with self._sf() as s:
            rows = await s.execute(sa.select(Chat.id, Chat.participants))
        return {r.id: r.participants for r in rows}

    async def max_message_ids(self) -> dict[int, int]:
        """Самый большой сохранённый message_id по каждому чату (чатов без сообщений нет)."""
        stmt = sa.select(Message.chat_id, sa.func.max(Message.message_id)).group_by(Message.chat_id)
        async with self._sf() as s:
            return {int(chat_id): int(top) for chat_id, top in await s.execute(stmt)}

    async def upsert_person(self, p: PersonInfo) -> None:
        """Создаёт или обновляет человека. Метку (label) не трогает."""
        ins = insert(Person).values(
            id=p.id,
            first_name=p.first_name,
            last_name=p.last_name,
            username=p.username,
            is_bot=p.is_bot,
        )
        stmt = ins.on_conflict_do_update(
            index_elements=[Person.id],
            set_={
                "first_name": ins.excluded.first_name,
                "last_name": ins.excluded.last_name,
                "username": ins.excluded.username,
                "is_bot": ins.excluded.is_bot,
                "updated_at": sa.func.now(),
            },
        )
        async with self._sf() as s, s.begin():
            await s.execute(stmt)

    async def save_message(self, m: MessageInfo) -> bool:
        """True, если сообщение новое. Повторная запись ничего не меняет."""
        stmt = (
            insert(Message)
            .values(**_message_values(m))
            .on_conflict_do_nothing(index_elements=[Message.chat_id, Message.message_id])
            .returning(Message.message_id)
        )
        async with self._sf() as s, s.begin():
            return (await s.execute(stmt)).first() is not None

    async def apply_edit(self, m: MessageInfo, edited_at: datetime) -> None:
        """Правка сообщения. Старый текст уходит в message_edits. Нет строки — вставляем.

        Текст не изменился — ничего не делаем: сообщение не помечаем изменённым.
        """
        async with self._sf() as s, s.begin():
            old = (
                await s.execute(
                    sa.select(Message.text)
                    .where(Message.chat_id == m.chat_id, Message.message_id == m.message_id)
                    .with_for_update()
                )
            ).scalar()
            if old is None:
                ins = insert(Message).values(**_message_values(m), edited=True)
                await s.execute(
                    ins.on_conflict_do_update(
                        index_elements=[Message.chat_id, Message.message_id],
                        set_={"text": ins.excluded.text, "edited": True},
                    )
                )
                return
            if old == m.text:
                return  # текст тот же (реакция, кнопки) — это не правка
            await s.execute(
                sa.insert(MessageEdit).values(
                    chat_id=m.chat_id,
                    message_id=m.message_id,
                    old_text=old,
                    edited_at=edited_at,
                )
            )
            await s.execute(
                sa.update(Message)
                .where(Message.chat_id == m.chat_id, Message.message_id == m.message_id)
                .values(text=m.text, edited=True)
            )

    async def mark_deleted(self, message_ids: list[int], chat_id: int | None, at: datetime) -> int:
        """Помечает сообщения удалёнными, возвращает число помеченных.

        chat_id=None: id сквозные только в личных чатах и обычных группах,
        поэтому трогаем только их; у супергрупп и каналов id свои в каждом чате.
        """
        stmt = (
            sa.update(Message)
            .where(Message.message_id.in_(message_ids), Message.deleted.is_(False))
            .values(deleted=True, deleted_at=at)
        )
        if chat_id is not None:
            stmt = stmt.where(Message.chat_id == chat_id)
        else:
            stmt = stmt.where(
                Message.chat_id.in_(
                    sa.select(Chat.id).where(
                        Chat.kind.in_([ChatKind.PRIVATE.value, ChatKind.GROUP.value])
                    )
                )
            )
        async with self._sf() as s, s.begin():
            return int((await s.execute(stmt)).rowcount)  # type: ignore[attr-defined]

    async def _get_state(self, table: _StateTable, chat_id: int) -> BackfillState | None:
        async with self._sf() as s:
            row = (
                await s.execute(
                    sa.select(table.oldest_message_id, table.done, table.messages).where(
                        table.chat_id == chat_id
                    )
                )
            ).first()
        if row is None:
            return None
        return BackfillState(chat_id, row.oldest_message_id, row.done, row.messages)

    async def _save_state(
        self,
        table: _StateTable,
        chat_id: int,
        oldest_message_id: int | None,
        done: bool,
        added: int,
    ) -> None:
        """Сохраняет прогресс загрузки; `added` прибавляется к счётчику."""
        ins = insert(table).values(
            chat_id=chat_id, oldest_message_id=oldest_message_id, done=done, messages=added
        )
        stmt = ins.on_conflict_do_update(
            index_elements=[table.chat_id],
            set_={
                "oldest_message_id": ins.excluded.oldest_message_id,
                "done": ins.excluded.done,
                "messages": table.messages + ins.excluded.messages,
                "updated_at": sa.func.now(),
            },
        )
        async with self._sf() as s, s.begin():
            await s.execute(stmt)

    async def get_backfill_state(self, chat_id: int) -> BackfillState | None:
        return await self._get_state(BackfillStateRow, chat_id)

    async def save_backfill_state(
        self, chat_id: int, oldest_message_id: int | None, done: bool, added: int
    ) -> None:
        await self._save_state(BackfillStateRow, chat_id, oldest_message_id, done, added)

    async def get_meta_state(self, chat_id: int) -> BackfillState | None:
        return await self._get_state(MetaStateRow, chat_id)

    async def save_meta_state(
        self, chat_id: int, oldest_message_id: int | None, done: bool, added: int
    ) -> None:
        await self._save_state(MetaStateRow, chat_id, oldest_message_id, done, added)

    async def save_meta(self, rows: list[MetaRow]) -> int:
        """Счётчики личного чата: дата и направление. Возвращает число новых строк."""
        if not rows:
            return 0
        stmt = (
            insert(MessageMeta)
            .values(
                [
                    {"chat_id": c, "message_id": m, "date": d, "is_outgoing": out}
                    for c, m, d, out in rows
                ]
            )
            .on_conflict_do_nothing(index_elements=[MessageMeta.chat_id, MessageMeta.message_id])
            .returning(MessageMeta.message_id)
        )
        async with self._sf() as s, s.begin():
            return len((await s.execute(stmt)).all())

    async def search(self, query: str, limit: int = 20) -> list[tuple[int, int]]:
        """(chat_id, message_id) по полнотекстовому индексу."""
        stmt = (
            sa.select(Message.chat_id, Message.message_id)
            .where(Message.tsv.op("@@")(sa.func.websearch_to_tsquery("russian", query)))
            .order_by(Message.date.desc(), Message.message_id.desc())
            .limit(limit)
        )
        async with self._sf() as s:
            return [(r.chat_id, r.message_id) for r in await s.execute(stmt)]
