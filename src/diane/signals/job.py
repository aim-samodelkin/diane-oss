"""Шаг worker «сигналы»: завести сигналы по свежим важным эпизодам и отправить их.

Сигнал заводится, только если последнее сообщение эпизода моложе `SIGNAL_MAX_AGE_HOURS`:
эпизоды из загруженной истории и разобранные после простоя остаются в итоге дня.
В тихие часы сигналы ждут (`pending`) и уходят утром подряд. Сверх лимита дня —
`over_limit`: эпизод и так попадёт в итог дня. Telegram недоступен — сигнал ждёт, пока
не выйдет срок; Telegram отверг текст — несколько попыток, потом `failed`.
В лог — только id и счётчики.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

from diane.config import Settings
from diane.notify import CheckedNotifier
from diane.signals.policy import day_start, in_quiet_hours, order_items
from diane.storage.alerts import Candidate, PendingAlert
from diane.views import ItemView, Keyboard, SignalView

log = logging.getLogger(__name__)

KEYS = ("created", "duplicate", "sent", "held", "over_limit", "expired", "dropped", "failed")

Render = Callable[[SignalView, datetime], tuple[str, Keyboard]]


class SignalStore(Protocol):
    """Часть `AlertsRepo`, нужная шагу."""

    async def fresh_candidates(self, since: datetime, min_importance: int) -> list[Candidate]: ...

    async def signaled_item_ids(self) -> set[int]: ...

    async def create(self, c: Candidate, item_ids: list[int], status: str) -> int | None: ...

    async def pending(self) -> list[PendingAlert]: ...

    async def sent_since(self, since: datetime) -> int: ...

    async def mark_sent(self, alert_id: int, message_id: int | None, now: datetime) -> None: ...

    async def set_status(self, alert_id: int, status: str) -> None: ...

    async def set_items(self, alert_id: int, item_ids: list[int]) -> None: ...

    async def send_failed(self, alert_id: int) -> int: ...

    async def view(self, alert_id: int) -> SignalView | None: ...


@dataclass
class SignalJob:
    store: SignalStore
    notifier: CheckedNotifier
    settings: Settings
    render: Render


async def signals_step(job: SignalJob, now: datetime) -> dict[str, int]:
    """Один проход: новые сигналы, потом очередь отправки. Счётчики по `KEYS`."""
    counts = dict.fromkeys(KEYS, 0)
    if not job.settings.signals_enabled:
        return counts
    await _create(job, now, counts)
    await _deliver(job, now, counts)
    return counts


async def _create(job: SignalJob, now: datetime, counts: dict[str, int]) -> None:
    s = job.settings
    since = now - timedelta(hours=s.signal_max_age_hours)
    candidates = await job.store.fresh_candidates(since, s.signal_min_importance)
    if not candidates:
        return
    shown = await job.store.signaled_item_ids()
    for c in candidates:
        ids = order_items(c.items)
        new = [i for i in ids if i not in shown]
        # все пункты эпизода уже были в сигналах — повтор не шлём
        duplicate = bool(ids) and not new
        status = "duplicate" if duplicate else "pending"
        if await job.store.create(c, ids if duplicate else new, status) is None:
            continue
        counts["duplicate" if duplicate else "created"] += 1
        shown.update(new)


async def _deliver(job: SignalJob, now: datetime, counts: dict[str, int]) -> None:
    s, store = job.settings, job.store
    pending = await store.pending()
    if not pending:
        return
    tz = ZoneInfo(s.timezone)
    quiet = in_quiet_hours(now.astimezone(tz).time(), s.signal_quiet_start, s.signal_quiet_end)
    max_age = timedelta(hours=s.signal_pending_max_hours)
    sent_today = await store.sent_since(day_start(now, tz))
    for p in pending:
        if now - p.end_at > max_age:
            await store.set_status(p.id, "expired")
            counts["expired"] += 1
            continue
        if quiet:
            counts["held"] += 1
            continue
        view = await store.view(p.id)
        if view is None or (view.items and not _open(view)):
            # пока сигнал ждал, владелец закрыл или отложил все его пункты — не шлём
            await store.set_status(p.id, "dropped")
            counts["dropped"] += 1
            continue
        if sent_today >= s.signal_daily_limit:
            await store.set_status(p.id, "over_limit")
            counts["over_limit"] += 1
            continue
        if len(_open(view)) < len(view.items):
            # закрытый пункт не должен оказаться главным: в сигнале — только открытые
            await store.set_items(p.id, [i.id for i in _open(view)])
            view = replace(view, items=_open(view))
        try:
            text, keyboard = job.render(view, now)
        except Exception as e:
            log.error("сигнал %s: не свёрстан, %s", p.id, type(e).__name__)
            await _rejected(job, p.id, counts)
            continue
        result = await job.notifier.send_checked(text, keyboard)
        if result.sent:
            await store.mark_sent(p.id, result.message_id, now)
            counts["sent"] += 1
            sent_today += 1
        elif result.rejected:
            await _rejected(job, p.id, counts)
        else:
            # сеть, 5xx или 429: попытку не тратим, вся очередь — в следующем тике.
            # Сигнал не потеряется: держит только срок SIGNAL_PENDING_MAX_HOURS.
            break


def _open(view: SignalView) -> list[ItemView]:
    return [i for i in view.items if i.status == "open"]


async def _rejected(job: SignalJob, alert_id: int, counts: dict[str, int]) -> None:
    """Этот сигнал не уходит (Telegram отверг текст или вёрстка упала): попытка, после
    SIGNAL_SEND_ATTEMPTS — failed. Остальные сигналы очереди это не держит."""
    if await job.store.send_failed(alert_id) >= job.settings.signal_send_attempts:
        await job.store.set_status(alert_id, "failed")
        counts["failed"] += 1
        log.warning("сигнал %s: не отправлен, попытки кончились", alert_id)
