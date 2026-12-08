"""Правила сигналов без базы и Telegram: тихие часы, начало суток, порядок пунктов."""

from datetime import datetime, time
from zoneinfo import ZoneInfo

# Главный пункт сигнала — то, что ждёт владельца; потом сроки и обещания.
TYPE_ORDER = (
    "request_to_me",
    "question_to_me",
    "deadline",
    "promise_mine",
    "promise_theirs",
    "decision",
)


def in_quiet_hours(local: time, start: time, end: time) -> bool:
    """Тихие часы [start, end). Окно может идти через полночь; start == end — их нет."""
    if start == end:
        return False
    if start < end:
        return start <= local < end
    return local >= start or local < end


def day_start(now: datetime, tz: ZoneInfo) -> datetime:
    """Полночь текущих суток по `tz`: с неё считается лимит сигналов."""
    local = now.astimezone(tz)
    return datetime.combine(local.date(), time(), tzinfo=tz)


def order_items(items: list[tuple[int, str, bool]]) -> list[int]:
    """id пунктов (id, тип, свой): главный первым. Внутри типа — свои пункты эпизода
    раньше упомянутых снова (старых), потом по порядку заведения."""
    rank = {t: n for n, t in enumerate(TYPE_ORDER)}
    ordered = sorted(items, key=lambda it: (rank.get(it[1], len(rank)), not it[2], it[0]))
    return [i for i, _, _ in ordered]
