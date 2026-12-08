"""Ответ агента → HTML для Telegram; запасной ответ без модели.

Метки `[S3]` (и `[S1, S3]`, `[S1][S3]`, `[S1–S3]` — правила в `markers`) в порядке
появления становятся номерами `[1]`; метки, которых нет среди источников ответа,
вырезаются. Источников больше 12 — первые по появлению, остальные — «…и ещё N». Внизу — «Источники»:
у супергруппы ссылка `t.me/c/…` («чат, дд.мм»), у остальных — дата, чат и цитата.
Весь текст модели и переписки экранируется. Длинный ответ режется, источники остаются.
"""

from collections.abc import Callable
from datetime import datetime
from html import escape
from zoneinfo import ZoneInfo

from diane.agent.markers import MARKER, TAIL, find_refs, refs_in
from diane.agent.types import AgentAnswer, Source
from diane.search.hybrid import Hit

QUOTE_MAX = 150
SOURCES_MAX = 12
HITS_MAX = 5

REASONS = {
    "budget": "Дневной лимит на модель исчерпан",
    "unavailable": "Модель сейчас недоступна",
    "error": "Не получилось разобрать ответ модели",
    "steps": "Не успела собрать ответ",
}


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def clip_quote(text: str) -> str:
    """Цитата источника в одну строку, до `QUOTE_MAX` символов."""
    return _clip(text, QUOTE_MAX)


def _day(at: datetime, tz: ZoneInfo) -> str:
    return f"{at.astimezone(tz):%d.%m}"


def _place(chat: str, at: datetime, link: str | None, quote: str, tz: ZoneInfo) -> str:
    """Супергруппа — ссылка «чат, дд.мм»; иначе «дд.мм, чат: «цитата»»."""
    title = escape(_clip(chat, 60))
    if link:
        return f'<a href="{escape(link)}">{title}, {_day(at, tz)}</a>'
    line = f"{_day(at, tz)}, {title}"
    if quote.strip():
        line += f": «{escape(_clip(quote, QUOTE_MAX))}»"
    return line


def _numbers(text: str, known: dict[str, Source]) -> dict[str, int]:
    """Номер источника: сперва по появлению в тексте, потом остальные из `sources`."""
    order: dict[str, int] = {}
    for ref in [*find_refs(text), *known]:
        if ref in known and ref not in order:
            order[ref] = len(order) + 1
    return order


def _body(text: str, order: dict[str, int], esc: Callable[[str], str] = escape) -> str:
    """Метки → номера по `order`; неизвестные метки вырезаются. Текст вокруг — через `esc`."""
    out: list[str] = []
    pos = 0
    for m in MARKER.finditer(text):
        out.append(esc(text[pos : m.start()]))
        nums: list[int] = []
        for ref in refs_in(m.group(2)):
            n = order.get(ref)
            if n is not None and n not in nums:
                nums.append(n)
        if nums:
            out.append(m.group(1) + "[" + ", ".join(str(n) for n in nums) + "]")
        pos = m.end()
    out.append(esc(text[pos:]))
    return "".join(out)


def _same(text: str) -> str:
    return text


def answer_plain(a: AgentAnswer) -> tuple[str, list[tuple[int, Source]]]:
    """Ответ простым текстом (для Mini App): метки → номера, как в `answer_html`, без
    экранирования и без обрезки. Источники — все процитированные, по номерам."""
    known = {s.ref: s for s in a.sources}
    text = a.text.strip()
    order = _numbers(text, known)
    cited = [(n, known[ref]) for ref, n in sorted(order.items(), key=lambda kv: kv[1])]
    return _body(text, order, _same).strip(), cited


def answer_html(a: AgentAnswer, tz: ZoneInfo, limit: int = 3900) -> str:
    known = {s.ref: s for s in a.sources}
    text = a.text.strip()
    numbered = _numbers(text, known)
    order = {ref: n for ref, n in numbered.items() if n <= SOURCES_MAX}
    tail = ""
    if order:
        lines = []
        for ref, n in sorted(order.items(), key=lambda kv: kv[1]):
            s = known[ref]
            lines.append(f"{n}. {_place(s.chat_title, s.at, s.link, s.quote, tz)}")
        if len(numbered) > len(order):
            lines.append(f"…и ещё {len(numbered) - len(order)}")
        tail = "\n\n<b>Источники</b>\n" + "\n".join(lines)
    room = max(limit - len(tail), 0)
    body = _body(text, order)
    if len(body) > room:
        cut = min(len(text), room)
        while cut > 0:
            raw = TAIL.sub("", text[:cut]).rstrip() + "…"
            body = _body(raw, order)
            if len(body) <= room:
                break
            # экранирование удлиняет текст: режем пропорционально, но хоть на символ
            cut = min(cut - 1, cut * room // len(body))
        else:
            body = ""
    return body + tail


def hits_html(hits: list[Hit], tz: ZoneInfo, reason: str) -> str:
    """Запасной ответ без модели: причина и до 5 найденных мест."""
    if not hits:
        return f"{escape(reason)}. Ничего не нашла."
    lines = [f"{escape(reason)}. Вот что нашла:"]
    for n, h in enumerate(hits[:HITS_MAX], start=1):
        place = _place(h.chat_title, h.at, h.link, h.text, tz)
        if h.link:
            place += f": «{escape(_clip(h.text, QUOTE_MAX))}»"
        lines.append(f"{n}. {place}")
    return "\n".join(lines)
