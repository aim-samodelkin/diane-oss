"""Недельная сводка по людям: три списка по contact_stats и вёрстка без модели.

1. Давно не общались — важные, с последнего контакта больше FACTOR × обычный интервал
   и больше MIN_DAYS дней.
2. Общение упало — важные, за 30 дней меньше RATIO от среднего за 30 дней по
   предыдущим 90 (если это среднее не меньше MIN_PREV).
3. Не ответил — все личные, последнее сообщение от собеседника старше HOURS и не старше
   MAX_DAYS, в нём «?» или в чате открыта просьба либо вопрос ко мне.

Боты и «игнорировать» — ни в одном списке. Пороги — в конфиге (WEEKLY_*).
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel

from diane.config import Settings
from diane.people.stats import Stats

TEMPLATE_FILE = "weekly_report.yaml"
TELEGRAM_LIMIT = 4096
NAME_MAX = 40
_DAY = timedelta(days=1)
_MONTHS = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)  # fmt: skip


@dataclass(frozen=True)
class PersonRow:
    chat_id: int
    name: str
    label: str | None
    is_bot: bool
    stats: Stats
    important: bool  # автоматически или меткой, без «игнорировать»
    last_text_question: bool  # в последнем входящем есть «?»
    open_ask_item: bool  # в чате открыт пункт «просьба ко мне» / «вопрос мне»


@dataclass(frozen=True)
class WeeklyLists:
    stale: list[PersonRow]
    dropped: list[PersonRow]
    unanswered: list[PersonRow]


class ListTemplate(BaseModel):
    title: str
    line: str


class WeeklyTemplate(BaseModel):
    title: str
    empty: str
    stale: ListTemplate
    dropped: ListTemplate
    unanswered: ListTemplate
    items: str
    footer: str


def load_weekly_template(path: Path) -> WeeklyTemplate:
    return WeeklyTemplate.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def _days(now: datetime, at: datetime) -> float:
    return (now - at) / _DAY


def _prev_avg(st: Stats) -> float:
    return st.msgs_prev90 / 3


def select_lists(rows: list[PersonRow], now: datetime, s: Settings) -> WeeklyLists:
    visible = [r for r in rows if not r.is_bot and r.label != "ignore"]
    stale: list[tuple[float, PersonRow]] = []
    dropped: list[tuple[float, PersonRow]] = []
    unanswered: list[tuple[float, PersonRow]] = []
    for r in visible:
        st = r.stats
        if r.important and st.median_gap_days is not None and st.last_contact_at is not None:
            gone = _days(now, st.last_contact_at)
            if gone > s.weekly_stale_factor * st.median_gap_days and gone > s.weekly_stale_min_days:
                stale.append((gone, r))
        prev = _prev_avg(st)
        dropped_now = st.msgs_30d < s.weekly_drop_ratio * prev
        if r.important and prev > 0 and prev >= s.weekly_drop_min_prev and dropped_now:
            dropped.append((st.msgs_30d / prev, r))
        if st.last_from_them and st.last_incoming_at is not None:
            age = now - st.last_incoming_at
            fits = (
                timedelta(hours=s.weekly_unanswered_hours)
                <= age
                <= timedelta(days=s.weekly_unanswered_max_days)
            )
            if fits and (r.last_text_question or r.open_ask_item):
                unanswered.append((age / _DAY, r))
    n = s.weekly_list_limit
    return WeeklyLists(
        stale=[r for _, r in sorted(stale, key=lambda x: (-x[0], x[1].chat_id))][:n],
        dropped=[r for _, r in sorted(dropped, key=lambda x: (x[0], x[1].chat_id))][:n],
        unanswered=[r for _, r in sorted(unanswered, key=lambda x: (-x[0], x[1].chat_id))][:n],
    )


def _name(r: PersonRow) -> str:
    name = " ".join(r.name.split()) or str(r.chat_id)
    if len(name) > NAME_MAX:
        name = name[: NAME_MAX - 1] + "…"
    return escape(name)


def _num(v: float) -> str:
    return str(round(v)) if v >= 1 else f"{v:.1f}".rstrip("0").rstrip(".")


def render_weekly(
    lists: WeeklyLists,
    open_items: int,
    overdue_items: int,
    now: datetime,
    t: WeeklyTemplate,
    tz: ZoneInfo,
) -> str:
    local = now.astimezone(tz)
    parts = [f"<b>{escape(t.title.format(date=f'{local.day} {_MONTHS[local.month - 1]}'))}</b>"]
    blocks: list[tuple[ListTemplate, list[str]]] = [
        (
            t.stale,
            [
                t.stale.line.format(
                    name=_name(r),
                    days=int(_days(now, r.stats.last_contact_at or now)),
                    usual=_num(r.stats.median_gap_days or 0),
                )
                for r in lists.stale
            ],
        ),
        (
            t.dropped,
            [
                t.dropped.line.format(
                    name=_name(r), now30=r.stats.msgs_30d, prev30=_num(_prev_avg(r.stats))
                )
                for r in lists.dropped
            ],
        ),
        (
            t.unanswered,
            [
                t.unanswered.line.format(
                    name=_name(r), days=int(_days(now, r.stats.last_incoming_at or now))
                )
                for r in lists.unanswered
            ],
        ),
    ]
    shown = [(lt, lines) for lt, lines in blocks if lines]
    if not shown:
        parts.append(escape(t.empty))
    for lt, lines in shown:
        parts.append(f"<b>{escape(lt.title)}</b>\n" + "\n".join(lines))
    parts.append(escape(t.items.format(open=open_items, overdue=overdue_items)))
    parts.append(escape(t.footer))
    text = "\n\n".join(parts)
    if len(text) > TELEGRAM_LIMIT:  # имена уже обрезаны; на всякий случай
        text = text[: TELEGRAM_LIMIT - 1] + "…"
    return text
