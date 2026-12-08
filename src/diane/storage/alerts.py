"""AlertsRepo: сигналы днём — отбор свежих эпизодов, очередь отправки, лимит, реакция владельца.

Тексты (краткое содержание, пункты) возвращаем только для карточки владельцу. В логи их не пишем.
"""

from dataclasses import dataclass
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from diane.storage.items import to_view
from diane.storage.models import ALERT_STATUSES, Alert, Chat, Episode, Feedback, Item
from diane.views import SignalView

REACTIONS = ("important", "not_important")
# Пункт из этих сигналов второй раз в сигнал не идёт: владелец его видел или увидит утром.
_SHOWN = ("pending", "sent")


@dataclass(frozen=True)
class Candidate:
    """Свежий эпизод без сигнала. `items` — открытые пункты эпизода: (id, тип, свой).
    Свой — заведён этим эпизодом; не свой — заведён раньше и упомянут снова."""

    episode_id: int
    chat_id: int
    end_at: datetime
    items: list[tuple[int, str, bool]]


@dataclass(frozen=True)
class PendingAlert:
    id: int
    end_at: datetime
    attempts: int


class AlertsRepo:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def fresh_candidates(self, since: datetime, min_importance: int) -> list[Candidate]:
        """Разобранные эпизоды важности от `min_importance`, последнее сообщение не раньше
        `since`, без сигнала. Старые эпизоды (история, простой) сюда не попадают."""
        stmt = (
            sa.select(Episode.id, Episode.chat_id, Episode.end_at)
            .outerjoin(Alert, Alert.episode_id == Episode.id)
            .where(
                Episode.status == "analyzed",
                Episode.importance >= min_importance,
                Episode.end_at >= since,
                Alert.id.is_(None),
            )
            .order_by(Episode.end_at, Episode.id)
        )
        async with self._sf() as s:
            episodes = (await s.execute(stmt)).all()
            if not episodes:
                return []
            ids = [e.id for e in episodes]
            rows = await s.execute(
                sa.select(Item.id, Item.type, Item.episode_id, Item.last_seen_episode_id)
                .where(
                    Item.status == "open",
                    sa.or_(Item.episode_id.in_(ids), Item.last_seen_episode_id.in_(ids)),
                )
                .order_by(Item.id)
            )
            items: dict[int, list[tuple[int, str, bool]]] = {i: [] for i in ids}
            for item_id, type_, own, seen in rows:
                if own in items:
                    items[own].append((item_id, type_, True))
                if seen in items and seen != own:
                    items[seen].append((item_id, type_, False))
        return [Candidate(e.id, e.chat_id, e.end_at, items[e.id]) for e in episodes]

    async def signaled_item_ids(self) -> set[int]:
        async with self._sf() as s:
            rows = await s.execute(sa.select(Alert.item_ids).where(Alert.status.in_(_SHOWN)))
            return {int(i) for (ids,) in rows for i in ids}

    async def create(self, c: Candidate, item_ids: list[int], status: str) -> int | None:
        """Новый сигнал. У эпизода уже есть сигнал — None."""
        _check_status(status)
        stmt = (
            insert(Alert)
            .values(
                episode_id=c.episode_id,
                chat_id=c.chat_id,
                status=status,
                item_ids=item_ids,
                end_at=c.end_at,
            )
            .on_conflict_do_nothing(index_elements=[Alert.episode_id])
            .returning(Alert.id)
        )
        async with self._sf() as s, s.begin():
            new_id = (await s.execute(stmt)).scalar()
        return None if new_id is None else int(new_id)

    async def pending(self) -> list[PendingAlert]:
        stmt = (
            sa.select(Alert.id, Alert.end_at, Alert.send_attempts)
            .where(Alert.status == "pending")
            .order_by(Alert.end_at, Alert.id)
        )
        async with self._sf() as s:
            return [PendingAlert(*row) for row in await s.execute(stmt)]

    async def sent_since(self, since: datetime) -> int:
        stmt = sa.select(sa.func.count()).where(Alert.status == "sent", Alert.sent_at >= since)
        async with self._sf() as s:
            return int((await s.execute(stmt)).scalar_one())

    async def mark_sent(self, alert_id: int, message_id: int | None, now: datetime) -> None:
        await self._update(
            alert_id,
            status="sent",
            message_id=message_id,
            sent_at=now,
            send_attempts=Alert.send_attempts + 1,
        )

    async def set_status(self, alert_id: int, status: str) -> None:
        _check_status(status)
        await self._update(alert_id, status=status)

    async def set_items(self, alert_id: int, item_ids: list[int]) -> None:
        await self._update(alert_id, item_ids=item_ids)

    async def send_failed(self, alert_id: int) -> int:
        """Отправка не прошла: +1 попытка. Возвращает число попыток."""
        stmt = (
            sa.update(Alert)
            .where(Alert.id == alert_id)
            .values(send_attempts=Alert.send_attempts + 1)
            .returning(Alert.send_attempts)
        )
        async with self._sf() as s, s.begin():
            return int((await s.execute(stmt)).scalar_one())

    async def view(self, alert_id: int) -> SignalView | None:
        async with self._sf() as s:
            return await _view(s, alert_id)

    async def react(
        self, alert_id: int, kind: str, now: datetime
    ) -> tuple[SignalView | None, bool]:
        """«Важно» / «Не важно»: реакция и строка feedback в одной транзакции.
        Та же реакция второй раз — без новой строки (`changed=False`)."""
        if kind not in REACTIONS:
            raise ValueError("реакция: important или not_important")
        async with self._sf() as s, s.begin():
            alert = await s.get(Alert, alert_id, with_for_update=True)
            if alert is None:
                return None, False
            changed = alert.reaction != kind
            if changed:
                alert.reaction = kind
                s.add(Feedback(target_type="alert", target_id=alert_id, kind=kind, created_at=now))
                await s.flush()
            return await _view(s, alert_id), changed

    async def _update(self, alert_id: int, **values: object) -> None:
        async with self._sf() as s, s.begin():
            await s.execute(sa.update(Alert).where(Alert.id == alert_id).values(**values))


def _check_status(status: str) -> None:
    if status not in ALERT_STATUSES:
        raise ValueError(f"статус сигнала: {', '.join(ALERT_STATUSES)}")


async def _view(s: AsyncSession, alert_id: int) -> SignalView | None:
    row = (
        await s.execute(
            sa.select(Alert, Chat.title, Episode.summary, Episode.importance_reason)
            .join(Chat, Chat.id == Alert.chat_id)
            .join(Episode, Episode.id == Alert.episode_id)
            .where(Alert.id == alert_id)
        )
    ).first()
    if row is None:
        return None
    alert, title, summary, reason = row
    ids = [int(i) for i in alert.item_ids]
    found = {}
    if ids:
        rows = await s.execute(
            sa.select(Item, Chat.title, Episode.end_at)
            .join(Chat, Chat.id == Item.chat_id)
            .join(Episode, Episode.id == Item.episode_id)
            .where(Item.id.in_(ids))
        )
        found = {i.id: to_view(i, t, seen) for i, t, seen in rows}
    return SignalView(
        alert_id=alert.id,
        chat_title=title,
        summary=summary or "",
        reason=reason or "",
        end_at=alert.end_at,
        items=[found[i] for i in ids if i in found],
        reaction=alert.reaction,
    )
