"""Оповещения владельцу: простой процессов по heartbeat и сбои задач.

Каждый процесс пишет heartbeat в базу. worker смотрит за reader, ботом и бэкапом, бот —
за worker. Простой — инцидент в `ops_incidents` и одно сообщение владельцу; восстановление —
второе. Не отправилось — повтор на следующем шаге. В тексте — только время и тип ошибки.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol
from zoneinfo import ZoneInfo

from diane.config import Settings
from diane.notify import RichNotifier
from diane.storage.ops import Incident

log = logging.getLogger(__name__)


class OpsStore(Protocol):
    async def beat(
        self, name: str, now: datetime, detail: dict[str, Any] | None = None
    ) -> None: ...

    async def heartbeats(self) -> dict[str, datetime]: ...

    async def open_incidents(self) -> dict[str, Incident]: ...

    async def open_incident(self, key: str, at: datetime, detail: str | None = None) -> bool: ...

    async def resolve(self, key: str, now: datetime) -> bool: ...

    async def pending(self, keys: set[str]) -> list[Incident]: ...

    async def mark_notified(self, incident_id: int, resolved: bool) -> None: ...


@dataclass(frozen=True)
class Watch:
    """Инцидент `key`, если heartbeat `heartbeat` старше `stale`."""

    key: str
    heartbeat: str
    stale: timedelta
    # heartbeat не было ни разу дольше `stale` после старта наблюдателя — тоже тревога
    # (бэкап, который ни разу не прошёл). Для процессов — нет: их могли ещё не запустить.
    missing_is_stale: bool = False


@dataclass(frozen=True)
class Transition:
    key: str
    kind: Literal["open", "resolve"]


# Что писать владельцу: (о ком, вид). Вид: down — простой, stale — давно не было, task — сбой.
_ABOUT: dict[str, tuple[str, str]] = {
    "reader_down": ("reader", "down"),
    "bot_down": ("бот", "down"),
    "worker_down": ("worker", "down"),
    "backup_stale": ("бэкап", "stale"),
    "daily_report_failed": ("итог дня", "report"),
    "daily_report_unsent": ("итог дня", "unsent"),
    "worker_tick_failed": ("worker", "tick"),
    "people_stats_failed": ("пересчёт статистики людей", "job"),
    "weekly_failed": ("недельная сводка", "job"),
    "memory_failed": ("карточки людей и групп", "job"),
    "signals_failed": ("сигналы днём", "job"),
}
WORKER_TASK_KEYS = frozenset(
    {
        "daily_report_failed",
        "daily_report_unsent",
        "worker_tick_failed",
        "people_stats_failed",
        "weekly_failed",
        "memory_failed",
        "signals_failed",
    }
)


def watches_for(process: Literal["worker", "bot"], s: Settings) -> list[Watch]:
    down = timedelta(minutes=s.health_stale_minutes)
    if process == "bot":
        return [Watch("worker_down", "worker", down)]
    watches = [Watch("reader_down", "reader", down), Watch("bot_down", "bot", down)]
    if s.s3_bucket:
        watches.append(Watch("backup_stale", "backup", timedelta(hours=s.backup_stale_hours), True))
    return watches


def decide(
    now: datetime,
    beats: dict[str, datetime],
    open_keys: set[str],
    watches: list[Watch],
    started_at: datetime | None = None,
) -> list[Transition]:
    """Какие инциденты открыть и закрыть.

    Нет heartbeat совсем — тревога только для `missing_is_stale`, и только если
    наблюдатель работает (`started_at`) дольше `stale`.
    """
    out = []
    for w in watches:
        at = beats.get(w.heartbeat)
        if at is None:
            at = started_at if w.missing_is_stale else None
            if at is None:
                continue
        stale = now - at > w.stale
        if stale and w.key not in open_keys:
            out.append(Transition(w.key, "open"))
        elif not stale and w.key in open_keys:
            out.append(Transition(w.key, "resolve"))
    return out


def _duration(d: timedelta) -> str:
    minutes = max(int(d.total_seconds() // 60), 0)
    hours, minutes = divmod(minutes, 60)
    return f"{hours} ч {minutes} мин" if hours else f"{minutes} мин"


def _since(at: datetime, now: datetime, tz: ZoneInfo) -> str:
    local = at.astimezone(tz)
    if local.date() == now.astimezone(tz).date():
        return f"{local:%H:%M}"
    return f"{local:%d.%m %H:%M}"


def incident_text(inc: Incident, now: datetime, tz: ZoneInfo) -> str:
    who, kind = _ABOUT.get(inc.key, (inc.key, "task"))
    detail = inc.detail or "ошибка"
    if inc.resolved_at is not None:
        if kind == "down":
            return f"✅ {who} снова на связи, простой {_duration(inc.resolved_at - inc.opened_at)}"
        if kind == "stale":
            return f"✅ {who} снова прошёл"
        if kind == "report":
            return f"✅ {who} собран"
        if kind == "unsent":
            return f"✅ {who} снова отправляется"
        return f"✅ {who} снова работает"
    if kind == "down":
        since, long = _since(inc.opened_at, now, tz), _duration(now - inc.opened_at)
        return f"⚠️ {who} не на связи с {since} ({long})"
    if kind == "stale":
        return f"⚠️ {who} не проходил с {_since(inc.opened_at, now, tz)}"
    if kind == "report":
        return f"⚠️ {who} не собран: {detail}. Пробую ещё раз."
    if kind == "unsent":
        return f"⚠️ {who} не отправился за сутки попыток. Посмотри /today"
    if kind == "job":
        return f"⚠️ {who}: сбой ({detail}). Пробую ещё раз."
    return f"⚠️ {who}: тики подряд с ошибкой ({detail})"


async def monitor_step(
    ops: OpsStore,
    notifier: RichNotifier,
    watches: list[Watch],
    now: datetime,
    tz: ZoneInfo,
    task_keys: set[str] | frozenset[str] = frozenset(),
    started_at: datetime | None = None,
) -> None:
    """Открыть и закрыть инциденты по heartbeat, сообщить владельцу о новых событиях.

    По каждому ключу сообщаем только о последнем инциденте: старые неотправленные
    (оповещения были выключены) отмечаем без сообщения, чтобы не прислать пачку.
    """
    beats = await ops.heartbeats()
    open_keys = set(await ops.open_incidents())
    for t in decide(now, beats, open_keys, watches, started_at):
        # простой — от последнего heartbeat до первого нового
        w = next(w for w in watches if w.key == t.key)
        at = beats.get(w.heartbeat) or started_at or now
        if t.kind == "open":
            await ops.open_incident(t.key, at)
            log.warning("инцидент открыт: %s", t.key)
        else:
            await ops.resolve(t.key, at)
            log.info("инцидент закрыт: %s", t.key)
    keys = {w.key for w in watches} | set(task_keys)
    latest: dict[str, Incident] = {}
    for inc in await ops.pending(keys):
        old = latest.get(inc.key)
        if old is not None:
            await ops.mark_notified(old.id, resolved=True)
        latest[inc.key] = inc
    for inc in latest.values():
        resolved = inc.resolved_at is not None
        if await notifier.send_rich(incident_text(inc, now, tz)) is None:
            log.warning("оповещение %s не отправлено, повторим", inc.key)
            continue
        await ops.mark_notified(inc.id, resolved=resolved)


@dataclass
class TaskAlarm:
    """Сбой задачи: `threshold` ошибок подряд — инцидент, первая удача — закрыть."""

    key: str
    threshold: int = 1
    _fails: int = field(default=0, init=False)

    async def failed(self, ops: OpsStore, now: datetime, error_kind: str) -> None:
        self._fails += 1
        if self._fails >= self.threshold and await ops.open_incident(self.key, now, error_kind):
            log.warning("инцидент открыт: %s (%s)", self.key, error_kind)

    async def ok(self, ops: OpsStore, now: datetime) -> None:
        self._fails = 0
        if await ops.resolve(self.key, now):
            log.info("инцидент закрыт: %s", self.key)


async def beat_loop(
    ops: OpsStore,
    name: str,
    interval: float,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """heartbeat процесса раз в `interval`. Ошибка — тип в лог, цикл живёт."""
    while True:
        try:
            await ops.beat(name, clock())
        except Exception as e:
            log.warning("heartbeat %s: %s", name, type(e).__name__)
        await sleep(interval)
