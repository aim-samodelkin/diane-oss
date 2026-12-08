"""Статистика общения по личному чату: чистые функции над датами сообщений.

Диалог — сообщения с паузами меньше `dialog_gap`. Обычный интервал — медиана
промежутков между началами диалогов (в днях), если диалогов не меньше трёх.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import median

MIN_DIALOGS_FOR_MEDIAN = 3
_DAY = timedelta(days=1)


@dataclass(frozen=True)
class Msg:
    at: datetime
    outgoing: bool


@dataclass(frozen=True)
class Stats:
    msgs_7d: int
    msgs_30d: int
    msgs_prev90: int  # сообщений в [now - 120 дн, now - 30 дн)
    msgs_365d: int
    out_365d: int
    dialogs_365d: int
    median_gap_days: float | None
    started_by_me: float | None  # доля диалогов, начатых владельцем
    last_contact_at: datetime | None
    last_incoming_at: datetime | None
    last_outgoing_at: datetime | None
    last_from_them: bool


def compute(msgs: Sequence[Msg], now: datetime, dialog_gap: timedelta) -> Stats:
    """Статистика по сообщениям одного чата. Порядок входа не важен."""
    ordered = sorted(msgs, key=lambda m: m.at)

    def since(days: int) -> int:
        border = now - days * _DAY
        return sum(1 for m in ordered if m.at >= border)

    starts: list[Msg] = []
    prev: Msg | None = None
    for m in ordered:
        if prev is None or m.at - prev.at >= dialog_gap:
            starts.append(m)
        prev = m
    gaps = [(b.at - a.at) / _DAY for a, b in zip(starts, starts[1:], strict=False)]
    incoming = [m.at for m in ordered if not m.outgoing]
    outgoing = [m.at for m in ordered if m.outgoing]
    return Stats(
        msgs_7d=since(7),
        msgs_30d=since(30),
        msgs_prev90=sum(1 for m in ordered if now - 120 * _DAY <= m.at < now - 30 * _DAY),
        msgs_365d=since(365),
        out_365d=sum(1 for m in ordered if m.outgoing and m.at >= now - 365 * _DAY),
        dialogs_365d=len(starts),
        median_gap_days=(
            round(float(median(gaps)), 2) if len(starts) >= MIN_DIALOGS_FOR_MEDIAN else None
        ),
        started_by_me=(
            round(sum(1 for s in starts if s.outgoing) / len(starts), 3) if starts else None
        ),
        last_contact_at=ordered[-1].at if ordered else None,
        last_incoming_at=incoming[-1] if incoming else None,
        last_outgoing_at=outgoing[-1] if outgoing else None,
        last_from_them=bool(ordered) and not ordered[-1].outgoing,
    )


def rank_important(
    stats: dict[int, Stats], top_n: int, min_messages: int
) -> dict[int, tuple[int, bool]]:
    """chat_id → (место по сообщениям за год, важный ли автоматически)."""
    order = sorted(stats, key=lambda c: (-stats[c].msgs_365d, c))
    return {
        c: (i, i <= top_n and stats[c].msgs_365d >= min_messages)
        for i, c in enumerate(order, start=1)
    }
