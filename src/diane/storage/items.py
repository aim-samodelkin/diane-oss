"""ItemsRepo: пункты для бота, кнопки владельца (статус + feedback), чаты и их режимы.

Тексты пунктов возвращаем только для показа владельцу в боте. В логи их не пишем.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from diane.items import SNOOZE_DAYS, ItemAction, next_status
from diane.storage.models import Chat, Episode, Feedback, Item, MemoryChat, Message
from diane.views import ChatView, Explanation, ItemView

_ACTIVE = ("open", "snoozed")
_MODES = {"full", "mentions", "off"}


@dataclass(frozen=True)
class ActionResult:
    """Итог нажатия. `view` — пункт после нажатия (None — пункта нет).

    `changed` — статус поменялся и записан feedback. `conflict` — «Вернуть» не вышло:
    уже есть открытый пункт с тем же ключом.
    """

    view: ItemView | None
    changed: bool
    conflict: bool = False


def view_stmt() -> sa.Select[Item, str, datetime]:
    """Пункт, название чата и конец эпизода — когда это было в переписке."""
    return (
        sa.select(Item, Chat.title, Episode.end_at)
        .join(Chat, Chat.id == Item.chat_id)
        .join(Episode, Episode.id == Item.episode_id)
    )


def to_view(i: Item, chat_title: str, seen_at: datetime | None = None) -> ItemView:
    return ItemView(
        id=i.id,
        explanation=Explanation(**i.explanation) if i.explanation and i.status in _ACTIVE else None,
        type=i.type,
        text=i.text,
        status=i.status,
        chat_id=i.chat_id,
        chat_title=chat_title,
        created_at=i.created_at,
        due_date=i.due_date,
        due_text=i.due_text,
        snoozed_until=i.snoozed_until,
        suggested_done=i.suggested_done_episode_id is not None,
        closed_by=i.closed_by,
        seen_at=seen_at,
        remind_at=i.remind_at,
    )


async def hint_counts(s: AsyncSession) -> dict[str, int]:
    """Как владелец поступил с пунктами, где модель подсказала «похоже, уже сделано».

    confirmed — нажал «Сделано»; snoozed — отложил (сейчас отложен или вернулся);
    cancelled — «Отменить» или «Не то»; untouched — открыт, не трогал;
    done_without_hint — нажал «Сделано» там, где подсказки не было (модель пропустила).
    Подсказка ставится только открытым и отложенным пунктам, так что она всегда
    была до нажатия.
    """
    hinted = Item.suggested_done_episode_id.is_not(None)
    woke_or_snoozed = sa.or_(
        Item.status == "snoozed", sa.and_(Item.status == "open", Item.snoozed_until.is_not(None))
    )

    def n(*where: sa.ColumnElement[bool]) -> sa.ColumnElement[int]:
        return sa.func.count().filter(*where)

    row = (
        await s.execute(
            sa.select(
                n(hinted, Item.status == "done", Item.closed_by.in_(("owner", "sam"))),
                n(hinted, woke_or_snoozed),
                n(
                    hinted,
                    Item.status == "cancelled",
                    Item.closed_by.in_(("owner", "sam", "wrong")),
                ),
                n(hinted, Item.status == "open", Item.snoozed_until.is_(None)),
                # Старые процессы могут писать прежнюю метку во время обновления.
                n(sa.not_(hinted), Item.status == "done", Item.closed_by.in_(("owner", "sam"))),
            )
        )
    ).one()
    keys = ("confirmed", "snoozed", "cancelled", "untouched", "done_without_hint")
    return {k: int(v) for k, v in zip(keys, row, strict=True)}


class ItemsRepo:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def get(self, item_id: int) -> ItemView | None:
        async with self._sf() as s:
            row = (await s.execute(view_stmt().where(Item.id == item_id))).first()
        return None if row is None else to_view(*row)

    async def apply(
        self,
        item_id: int,
        action: ItemAction,
        now: datetime,
        snooze_days: int | None = None,
    ) -> ActionResult:
        """Нажатие кнопки: новый статус и строка feedback в одной транзакции."""
        if action is ItemAction.SNOOZE and snooze_days not in SNOOZE_DAYS:
            raise ValueError("snooze_days: 1, 3 или 7")
        async with self._sf() as s, s.begin():
            row = (
                await s.execute(view_stmt().where(Item.id == item_id).with_for_update(of=Item))
            ).first()
            if row is None:
                return ActionResult(None, changed=False)
            item, title, seen_at = row
            status = next_status(item.status, action)
            if status is None:
                return ActionResult(to_view(item, title, seen_at), changed=False)
            values: dict[str, object] = {"status": status, "updated_at": now}
            if status not in _ACTIVE:
                values |= {"explanation": None, "card_checked_at": None, "card_retry_at": None}
            if action is ItemAction.ARCHIVE:
                values |= {"in_focus": False, "snoozed_until": None, "remind_at": None}
            elif action is ItemAction.UNDO:
                if item.status == "archived":
                    values |= {"in_focus": True, "suggested_done_episode_id": None}
                values |= {"closed_at": None, "closed_by": None, "snoozed_until": None}
                # владелец открыл пункт сам: неотправленное напоминание больше не нужно
                if item.remind_at is not None and item.reminded_at is None:
                    values |= {"remind_at": None}
            elif action is ItemAction.SNOOZE:
                assert snooze_days is not None  # noqa: S101 — проверено выше
                until = now + timedelta(days=snooze_days)
                values |= {"snoozed_until": until}
                # неотправленное напоминание — туда же: владелец отложил на позже
                if item.remind_at is not None and item.reminded_at is None:
                    values |= {"remind_at": until}
            else:
                closed_by = "wrong" if action is ItemAction.WRONG else "owner"
                values |= {"closed_at": now, "closed_by": closed_by, "snoozed_until": None}
            try:
                async with s.begin_nested():
                    await s.execute(sa.update(Item).where(Item.id == item_id).values(**values))
            except IntegrityError:
                # «Вернуть», а модель уже завела такой же открытый пункт
                return ActionResult(to_view(item, title, seen_at), changed=False, conflict=True)
            s.add(
                Feedback(
                    target_type="item",
                    target_id=item_id,
                    kind=action.value,
                    snooze_days=snooze_days if action is ItemAction.SNOOZE else None,
                )
            )
            await s.flush()
            await s.refresh(item)
            return ActionResult(to_view(item, title, seen_at), changed=True)

    async def page(
        self, types: Sequence[str], offset: int, limit: int
    ) -> tuple[list[ItemView], int]:
        """Открытые и отложенные пункты этих типов: сначала с ближним сроком, потом новые."""
        where = sa.and_(Item.type.in_(list(types)), Item.status.in_(_ACTIVE))
        stmt = (
            view_stmt()
            .where(where)
            .order_by(Item.due_date.asc().nulls_last(), Item.created_at.desc(), Item.id.desc())
            .offset(offset)
            .limit(limit)
        )
        async with self._sf() as s:
            views = [to_view(*r) for r in await s.execute(stmt)]
            total = (await s.execute(sa.select(sa.func.count()).where(where))).scalar_one()
        return views, int(total)

    async def wake_snoozed(self, now: datetime) -> int:
        """Отложенные с истёкшим сроком снова открыты. `snoozed_until` оставляем: по нему
        итог дня показывает «вернулись после «Отложить»»."""
        async with self._sf() as s, s.begin():
            result = await s.execute(
                sa.update(Item)
                .where(Item.status == "snoozed", Item.snoozed_until <= now)
                .values(status="open", updated_at=now)
            )
        return int(result.rowcount)  # type: ignore[attr-defined]

    async def chats(
        self, query: str | None, since: datetime, offset: int, limit: int
    ) -> tuple[list[ChatView], int]:
        """Чаты (без каналов и ботов) по числу сообщений с `since`.

        Без `query` — только чаты, где с `since` что-то было; с `query` — все, у кого
        в названии есть эта строка.
        """
        recent = (
            sa.select(Message.chat_id, sa.func.count().label("n"))
            .where(Message.date >= since)
            .group_by(Message.chat_id)
            .subquery()
        )
        n = sa.func.coalesce(recent.c.n, 0)
        where = [Chat.kind != "channel", Chat.is_bot.is_(False)]
        if query:
            escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            where.append(Chat.title.ilike(f"%{escaped}%", escape="\\"))
        else:
            where.append(recent.c.n.is_not(None))
        base = sa.select(Chat, n.label("n")).outerjoin(recent, recent.c.chat_id == Chat.id)
        stmt = (
            base.where(*where).order_by(n.desc(), Chat.title, Chat.id).offset(offset).limit(limit)
        )
        count = sa.select(sa.func.count()).select_from(
            sa.select(Chat.id)
            .outerjoin(recent, recent.c.chat_id == Chat.id)
            .where(*where)
            .subquery()
        )
        async with self._sf() as s:
            views = [
                ChatView(c.id, c.kind, c.title, c.mode, int(cnt), is_client=c.is_client)
                for c, cnt in await s.execute(stmt)
            ]
            total = (await s.execute(count)).scalar_one()
        return views, int(total)

    async def chat(self, chat_id: int, since: datetime) -> ChatView | None:
        """Один чат с числом сообщений с `since`."""
        n = (
            sa.select(sa.func.count())
            .where(Message.chat_id == chat_id, Message.date >= since)
            .scalar_subquery()
        )
        stmt = (
            sa.select(Chat, n, MemoryChat.text)
            .outerjoin(MemoryChat, MemoryChat.chat_id == Chat.id)
            .where(Chat.id == chat_id)
        )
        async with self._sf() as s:
            row = (await s.execute(stmt)).first()
        if row is None:
            return None
        c, cnt, card = row
        return ChatView(
            c.id, c.kind, c.title, c.mode, int(cnt), is_client=c.is_client, card_text=card
        )

    async def set_chat_mode(self, chat_id: int, mode: str) -> ChatView | None:
        """Ручной режим чата. reader его не перезапишет (`mode_manual`)."""
        if mode not in _MODES:
            raise ValueError("режим: full, mentions или off")
        async with self._sf() as s, s.begin():
            chat = await s.get(Chat, chat_id, with_for_update=True)
            if chat is None:
                return None
            if chat.kind == "private" and mode == "mentions":
                raise ValueError("у личного чата нет режима mentions")
            chat.mode = mode
            chat.mode_manual = True
            chat.updated_at = sa.func.now()
        return ChatView(chat.id, chat.kind, chat.title, mode, 0, is_client=chat.is_client)
