"""Окно итога дня: «с прошлого итога до 21:00 сегодня» по часовому поясу владельца."""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

# Первый итог (прошлых нет): слот, прошедший дольше этого, не догоняем — ждём следующий.
# Иначе после первой выкатки в 18:00 пришёл бы вчерашний итог.
FIRST_RUN_GRACE = timedelta(hours=1)


def due_slot(now: datetime, last_end: datetime | None, at: time, tz: ZoneInfo) -> datetime | None:
    """Слот итога, который пора собрать: последний момент `at` (по `tz`) не позже `now`.

    None — этот слот уже собран (`last_end` не раньше него). После простоя worker
    возвращается только последний слот: один итог за всё время с прошлого. Итогов ещё
    не было — только слот, прошедший не больше `FIRST_RUN_GRACE` назад.
    """
    local = now.astimezone(tz)
    slot = datetime.combine(local.date(), at, tzinfo=tz)
    if slot > local:
        slot = datetime.combine(local.date() - timedelta(days=1), at, tzinfo=tz)
    if last_end is not None and last_end >= slot:
        return None
    if last_end is None and local - slot > FIRST_RUN_GRACE:
        return None
    return slot


def window_start(last_end: datetime | None, end: datetime) -> datetime:
    """Начало окна: конец прошлого итога, а для первого — сутки назад."""
    return last_end if last_end is not None else end - timedelta(hours=24)
