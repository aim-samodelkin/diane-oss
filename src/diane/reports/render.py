"""Вёрстка итога: HTML для Telegram, сквозные номера пунктов, кнопки-номера.

Тексты пунктов и «Главного» — из переписки: экранируем и в лог не пишем.
"""

from dataclasses import dataclass
from datetime import date, datetime
from html import escape
from typing import Literal
from zoneinfo import ZoneInfo

from diane.bot.callbacks import item_button
from diane.items import due_phrase
from diane.reports.template import ReportTemplate, Section
from diane.views import Button, ItemView, Keyboard, StaleItem

MAX_TEXT = 4000  # лимит Telegram 4096, запас на разметку
ITEM_TEXT_MAX = 200
BUTTONS_PER_ROW = 8
MONTHS = (
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
)


@dataclass(frozen=True)
class ReportData:
    kind: Literal["daily", "today"]
    start: datetime
    end: datetime
    tz: ZoneInfo
    highlights: list[str]
    new_items: list[ItemView]
    stale: list[StaleItem]
    open_count: int
    episodes: int


@dataclass(frozen=True)
class Rendered:
    text: str
    keyboard: Keyboard
    item_ids: list[int]
    empty: bool = False


@dataclass
class _Block:
    section: Section
    entries: list[tuple[ItemView, str]]  # пункт и пометка после него
    shown: int = 0


def _short(text: str, limit: int = ITEM_TEXT_MAX) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _item_line(n: int, v: ItemView, mark: str, today: date) -> str:
    line = f"{n}. {escape(_short(v.text))} — <i>{escape(_short(v.chat_title, 60))}</i>"
    if v.due_date is not None:
        line += f", срок {due_phrase(v.due_date, today)}"
    if mark:
        line += f" · {escape(mark)}"
    return line


def _title(tpl: ReportTemplate, d: ReportData) -> str:
    if d.kind == "today":
        since = d.start.astimezone(d.tz)
        return tpl.title_today.format(since=f"{since:%d.%m %H:%M}")
    day = d.end.astimezone(d.tz)
    return tpl.title.format(date=f"{day.day} {MONTHS[day.month - 1]}")


def _blocks(tpl: ReportTemplate, d: ReportData) -> list[_Block]:
    blocks = []
    for sec in tpl.sections:
        if sec.key == "highlights":
            continue
        if sec.key == "stale":
            entries = [(s.item, tpl.stale_reasons.get(s.reason, "")) for s in d.stale]
        else:
            entries = [(v, "") for v in d.new_items if v.type in sec.types]
        if entries:
            blocks.append(_Block(sec, entries, shown=min(len(entries), tpl.section_limit)))
    return blocks


def _compose(tpl: ReportTemplate, d: ReportData, blocks: list[_Block]) -> tuple[str, list[int]]:
    parts = [f"<b>{escape(_title(tpl, d))}</b>"]
    ids: list[int] = []
    by_key = {b.section.key: b for b in blocks}
    for sec in tpl.sections:
        if sec.key == "highlights":
            if d.highlights:
                bullets = "\n".join(f"• {escape(_short(h, 300))}" for h in d.highlights)
                parts.append(f"<b>{escape(sec.title)}</b>\n{bullets}")
            continue
        block = by_key.get(sec.key)
        if block is None or block.shown == 0:
            continue
        lines = []
        for v, mark in block.entries[: block.shown]:
            ids.append(v.id)
            lines.append(_item_line(len(ids), v, mark, d.end.astimezone(d.tz).date()))
        hidden = len(block.entries) - block.shown
        if hidden:
            lines.append(escape(tpl.more.format(n=hidden)))
        parts.append(f"<b>{escape(sec.title)}</b>\n" + "\n".join(lines))
    parts.append(escape(tpl.footer.format(episodes=d.episodes, open_count=d.open_count)))
    return "\n\n".join(parts), ids


def render(tpl: ReportTemplate, d: ReportData, webapp_url: str | None = None) -> Rendered:
    """Итог по шаблону. Длиннее `MAX_TEXT` — пункты убираются с конца.

    С `webapp_url` под номерами — кнопка «Открыть Дайану» (Mini App).
    """
    if not d.highlights and not d.new_items and not d.stale:
        text = f"<b>{escape(_title(tpl, d))}</b>\n\n{escape(tpl.empty)}"
        return Rendered(text, [], [], empty=True)
    blocks = _blocks(tpl, d)
    text, ids = _compose(tpl, d, blocks)
    while len(text) > MAX_TEXT:
        last = next((b for b in reversed(blocks) if b.shown > 0), None)
        if last is None:
            break
        last.shown -= 1
        text, ids = _compose(tpl, d, blocks)
    return Rendered(text, number_keyboard(ids, webapp_url), ids)


def number_keyboard(item_ids: list[int], webapp_url: str | None = None) -> Keyboard:
    """Кнопки-номера 1…N по 8 в ряд; номер открывает карточку пункта. Последний ряд —
    «Открыть Дайану», если есть адрес Mini App."""
    buttons = [item_button(n, i) for n, i in enumerate(item_ids, start=1)]
    rows = [buttons[k : k + BUTTONS_PER_ROW] for k in range(0, len(buttons), BUTTONS_PER_ROW)]
    if webapp_url:
        rows.append([Button("Открыть Дайану", web_app=webapp_url)])
    return rows
