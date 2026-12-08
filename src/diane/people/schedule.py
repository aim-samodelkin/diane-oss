"""Слоты задач по расписанию: ежедневные (статистика, карточки) и недельная сводка.

Как у итога дня: «пора ли» решается на каждом тике worker по последнему выполненному
слоту. После простоя — один прогон за последний слот.
"""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

# Недельная сводка впервые: слот, прошедший дольше этого, не догоняем — ждём следующий.
FIRST_RUN_GRACE = timedelta(hours=1)


def _last_daily(now: datetime, at: time, tz: ZoneInfo) -> datetime:
    local = now.astimezone(tz)
    slot = datetime.combine(local.date(), at, tzinfo=tz)
    return slot if slot <= local else slot - timedelta(days=1)


def daily_due(now: datetime, last_slot: datetime | None, at: time, tz: ZoneInfo) -> datetime | None:
    """Последний слот `at` не позже `now`, если он ещё не выполнен. Прогонов не было —
    слот сейчас же (статистика нужна с первого дня)."""
    slot = _last_daily(now, at, tz)
    if last_slot is not None and last_slot >= slot:
        return None
    return slot


def weekly_due(
    now: datetime, last_slot: datetime | None, weekday: int, at: time, tz: ZoneInfo
) -> datetime | None:
    """Последний слот «`weekday` в `at`» не позже `now`, если он ещё не выполнен.

    Сводок ещё не было — только слот, прошедший не больше `FIRST_RUN_GRACE` назад.
    """
    slot = _last_daily(now, at, tz)
    slot -= timedelta(days=(slot.weekday() - weekday) % 7)
    if last_slot is not None and last_slot >= slot:
        return None
    if last_slot is None and now - slot > FIRST_RUN_GRACE:
        return None
    return slot
