"""Экраны бота: текст (HTML) и кнопки. Чистые функции, без Telegram и базы."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from html import escape
from zoneinfo import ZoneInfo

from diane.agent.types import Draft, ForwardMatch, PersonBrief, PersonRef
from diane.bot.callbacks import AlertCb, ChatCb, FwdCb, ItemCb, ListCb, PersonCb, item_button
from diane.items import TYPE_LABELS, due_phrase
from diane.people.stats import Stats
from diane.storage.ops import StatusData
from diane.views import Button, ChatView, ItemView, Keyboard, PersonView, SignalView

PAGE_SIZE = 10
TELEGRAM_MAX = 4096
TEXT_MAX = 200  # 10 строк списка с запасом до лимита Telegram 4096

TABS: dict[str, tuple[str, list[str]]] = {
    "mine": ("Я обещал", ["promise_mine"]),
    "theirs": ("Мне обещали", ["promise_theirs"]),
    "wait": ("Ждут меня", ["request_to_me", "question_to_me"]),
}
MODE_LABELS = {"full": "читаю всё", "mentions": "только про меня", "off": "выключен"}
COMMANDS = (
    ("today", "итог с прошлого вечера до сейчас"),
    ("promises", "открытые обещания, просьбы и вопросы"),
    ("chats", "какие чаты читаю; /chats текст — поиск"),
    ("people", "люди: с кем общаюсь и карточки; /people имя — поиск"),
    ("who", "справка по человеку: /who имя"),
    ("status", "здоровье системы"),
)


ASK_HINT = (
    "Спроси меня обычным текстом — найду в переписке и отвечу со ссылками. "
    "Например: «что решили с поставкой в октябре?»"
)


@dataclass(frozen=True)
class Screen:
    text: str
    keyboard: Keyboard


def _short(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _short_keep_lines(text: str, limit: int) -> str:
    """Как `_short`, но переносы строк оставляем (карточка — по строкам)."""
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _rows(buttons: list[Button], per_row: int = 5) -> Keyboard:
    return [buttons[k : k + per_row] for k in range(0, len(buttons), per_row)]


def start_screen() -> Screen:
    lines = [f"/{name} — {about}" for name, about in COMMANDS]
    text = (
        "Я Дайана. Читаю твою переписку и каждый вечер в 21:00 присылаю итог дня.\n"
        "Номер пункта в итоге открывает карточку с кнопками.\n"
        f"{ASK_HINT}\n\n" + "\n".join(lines)
    )
    return Screen(text, [])


def help_screen() -> Screen:
    lines = [f"/{name} — {about}" for name, about in COMMANDS]
    return Screen(f"{ASK_HINT}\n\nКоманды:\n" + "\n".join(lines), [])


def _status_line(v: ItemView, tz: ZoneInfo) -> str | None:
    if v.status == "archived":
        return "В архиве"
    if v.status == "done":
        return "✓ Закрыла Дайана" if v.closed_by == "auto" else "✓ Сделано"
    if v.status == "cancelled":
        return "✗ Не то" if v.closed_by == "wrong" else "✗ Отменено"
    if v.status == "snoozed" and v.snoozed_until is not None:
        return f"⏸ Отложено до {v.snoozed_until.astimezone(tz):%d.%m}"
    return None


def _card_text(v: ItemView, tz: ZoneInfo, today: date | None) -> str:
    label = TYPE_LABELS.get(v.type, v.type)
    lines = [
        f"<b>{escape(label)}</b> · {escape(_short(v.chat_title, 60))}",
        escape(_short(v.text, 1000)),
    ]
    if v.explanation:
        card = v.explanation
        lines.append("")
        lines.extend(escape(t) for t in (card.context, card.follow_up) if t)
        if card.reason:
            lines.append(f"<b>{escape(card.reason)}</b>\n")
    if v.due_date is not None:
        lines.append(f"Срок: {due_phrase(v.due_date, today)}")
    # дата переписки, а не разбора: пункты из загруженной истории разобраны позже
    seen = v.seen_at or v.created_at
    lines.append(f"Из переписки {seen.astimezone(tz):%d.%m}")
    if v.suggested_done and v.status == "open":
        lines.append("Похоже, уже сделано")
    status = _status_line(v, tz)
    if status:
        lines.append(f"\n{status}")
    return "\n".join(lines)


def _item_actions(status: str, data: Callable[[str, int], str]) -> Keyboard:
    """Кнопки пункта по статусу. `data(action, days)` — данные кнопки."""

    def b(text: str, action: str) -> Button:
        return Button(text, data(action, 0))

    close = [b("Сделано", "done"), b("Отменить", "cancel")]
    if status == "open":
        return [close, [b("Отложить", "snz"), b("Не то", "wrong")]]
    if status == "snoozed":
        return [close, [b("Отложить ещё", "snz"), b("Вернуть", "undo")]]
    return [[b("Вернуть", "undo")]]


def _snooze_rows(data: Callable[[str, int], str]) -> Keyboard:
    def b(text: str, days: int) -> Button:
        return Button(text, data("snooze", days))

    return [[b("Завтра", 1), b("3 дня", 3), b("Неделя", 7)], [Button("← Назад", data("back", 0))]]


def item_url(webapp_url: str, item_id: int) -> str:
    """Mini App сразу на пункте: `…/app/?item=5`."""
    return f"{webapp_url}?item={item_id}"


def _context_row(webapp_url: str | None, item_id: int) -> Keyboard:
    """Кнопка «Контекст»: Mini App на пункте. Нет адреса Mini App — кнопки нет."""
    return [[Button("Контекст", web_app=item_url(webapp_url, item_id))]] if webapp_url else []


# Типы пунктов, на которые владельцу нужно ответить: у них есть кнопка «Подготовь ответ».
DRAFT_TYPES = ("request_to_me", "question_to_me")


def _draft_row(v: ItemView) -> Keyboard:
    if v.type in DRAFT_TYPES and v.status in ("open", "snoozed"):
        return [[Button("Подготовь ответ", ItemCb(a="draft", id=v.id).pack())]]
    return []


def item_card(
    v: ItemView, tz: ZoneInfo, today: date | None = None, webapp_url: str | None = None
) -> Screen:
    kb = _item_actions(v.status, lambda a, d: ItemCb(a=a, id=v.id, d=d).pack())
    kb += _draft_row(v)
    kb += _context_row(webapp_url, v.id)
    return Screen(_card_text(v, tz, today), kb)


def draft_keyboard(item_id: int) -> Keyboard:
    """Под черновиком по пункту: ещё один вариант и жалоба."""
    return [
        [
            Button("Ещё вариант", ItemCb(a="draft", id=item_id).pack()),
            Button("Плохой черновик", ItemCb(a="bad", id=item_id).pack()),
        ]
    ]


def _fit(text: str, limit: int) -> str:
    """Экранированный текст не длиннее `limit`: режем исходный, пока не влезет."""
    text = text.strip()
    while len(escape(text)) > limit:
        text = text[: max(1, int(len(text) * 0.9))].rstrip()
        if len(text) <= 1:
            break
    return escape(text)


def draft_screen(chat_title: str, draft: Draft, keyboard: Keyboard) -> Screen:
    """Черновик ответа: заголовок с чатом, предупреждение, текст в `<pre>` (у него кнопка
    «Копировать»), заметка. Не длиннее 4096 символов Telegram."""
    head = f"<b>Черновик ответа · {_fit(chat_title, 80)}</b>"
    lines = [head, "Не отправлен: скопируй и отправь сам.", ""]
    note = _fit(draft.note, 600) if draft.note.strip() else ""
    room = TELEGRAM_MAX - len("\n".join(lines)) - len("<pre></pre>") - len(note) - 4
    lines.append(f"<pre>{_fit(draft.text, max(room, 200))}</pre>")
    if note:
        lines += ["", note]
    return Screen("\n".join(lines), keyboard)


def reminder_screen(
    v: ItemView, tz: ZoneInfo, today: date | None = None, webapp_url: str | None = None
) -> Screen:
    """Напоминание о пункте: карточка с её кнопками под заголовком."""
    card = item_card(v, tz, today, webapp_url)
    return Screen("⏰ <b>Напоминание</b>\n\n" + card.text, card.keyboard)


FORWARD_UNMATCHED = "Не нашла это сообщение в переписке, которую читаю."
# «Напомнить»: подпись и через сколько часов; 0 — завтра в 9 по TIMEZONE.
REMIND_CHOICES = (
    ("Через 3 часа", 3),
    ("Завтра в 9", 0),
    ("Через 3 дня", 72),
    ("Через неделю", 168),
)


def _forward_text(match: ForwardMatch | None, tz: ZoneInfo) -> str:
    if match is None:
        return FORWARD_UNMATCHED
    when = match.at.astimezone(tz)
    return f"Нашла в «{escape(_short(match.chat_title, 60))}», {when:%d.%m %H:%M}."


def forward_menu(match: ForwardMatch | None, tz: ZoneInfo) -> Screen:
    """Ответ на пересланное сообщение. Нашлось — пункт, напоминание, черновик, контекст; не
    нашлось — только черновик и контекст: пункту нужны чат и эпизод."""
    talk = [
        Button("Черновик ответа", FwdCb(a="draft").pack()),
        Button("Контекст", FwdCb(a="ctx").pack()),
    ]
    if match is None:
        return Screen(_forward_text(None, tz), [talk])
    item = [Button("Пункт", FwdCb(a="item").pack()), Button("Напомнить", FwdCb(a="remind").pack())]
    return Screen(_forward_text(match, tz), [item, talk])


def remind_menu(match: ForwardMatch, tz: ZoneInfo) -> Screen:
    buttons = [Button(text, FwdCb(a="rem", h=h).pack()) for text, h in REMIND_CHOICES]
    kb = [*_rows(buttons, 2), [Button("← Назад", FwdCb(a="back").pack())]]
    return Screen(_forward_text(match, tz) + "\n\nКогда напомнить?", kb)


def snooze_menu(v: ItemView, tz: ZoneInfo, today: date | None = None) -> Screen:
    kb = _snooze_rows(lambda a, d: ItemCb(a=a, id=v.id, d=d).pack())
    return Screen(_card_text(v, tz, today) + "\n\nОтложить на сколько?", kb)


def _signal_text(v: SignalView, tz: ZoneInfo, today: date) -> str:
    end = v.end_at.astimezone(tz)
    when = f"в {end:%H:%M}" if end.date() == today else f"{end:%d.%m} в {end:%H:%M}"
    lines = [f"⚡ <b>Важное</b> · {escape(_short(v.chat_title, 60))}"]
    if v.summary:
        lines.append(escape(_short(v.summary, 600)))
    if v.reason:
        lines.append(f"<i>{escape(_short(v.reason, 200))}</i>")
    lines.append(f"Последнее сообщение {when}")
    if v.items:
        main = v.items[0]
        lines += ["", f"<b>{escape(TYPE_LABELS.get(main.type, main.type))}</b>"]
        lines.append(escape(_short(main.text, 1000)))
        if main.due_date is not None:
            lines.append(f"Срок: {due_phrase(main.due_date, today)}")
        if main.suggested_done and main.status == "open":
            lines.append("Похоже, уже сделано")
        status = _status_line(main, tz)
        if status:
            lines.append(status)
    if len(v.items) > 1:
        lines.append(f"\nЕщё в этом разговоре: {len(v.items) - 1}")
    return "\n".join(lines)


def signal_card(v: SignalView, tz: ZoneInfo, today: date, webapp_url: str | None = None) -> Screen:
    """Сигнал: эпизод, главный пункт карточкой этапа 4 с теми же кнопками и «Контекст»,
    номера остальных пунктов (открывают обычную карточку) и «Важно» / «Не важно»."""
    kb: Keyboard = []
    if v.items:
        main = v.items[0]
        kb += _item_actions(main.status, lambda a, d: AlertCb(a=a, id=v.alert_id, d=d).pack())
        kb += _context_row(webapp_url, main.id)
        others = [item_button(n, i.id) for n, i in enumerate(v.items[1:], start=2)]
        kb += _rows(others)

    def mark(text: str, kind: str) -> str:
        return ("• " if v.reaction == kind else "") + text

    kb.append(
        [
            Button(mark("Важно", "important"), AlertCb(a="up", id=v.alert_id).pack()),
            Button(mark("Не важно", "not_important"), AlertCb(a="down", id=v.alert_id).pack()),
        ]
    )
    return Screen(_signal_text(v, tz, today), kb)


def signal_snooze_menu(v: SignalView, tz: ZoneInfo, today: date) -> Screen:
    kb = _snooze_rows(lambda a, d: AlertCb(a=a, id=v.alert_id, d=d).pack())
    return Screen(_signal_text(v, tz, today) + "\n\nОтложить на сколько?", kb)


def _nav(prev_data: str | None, next_data: str | None) -> list[Button]:
    row = []
    if prev_data:
        row.append(Button("←", prev_data))
    if next_data:
        row.append(Button("→", next_data))
    return row


def items_list(
    tab: str,
    items: list[ItemView],
    total: int,
    page: int,
    card: int = 0,
    today: date | None = None,
) -> Screen:
    title, _ = TABS[tab]
    tabs = [
        Button(("• " if key == tab else "") + name, ListCb(tab=key, page=0, c=card).pack())
        for key, (name, _) in TABS.items()
    ]
    lines = [f"<b>{escape(title)}</b> · {total}"]
    first = page * PAGE_SIZE + 1
    for n, v in enumerate(items, start=first):
        chat = escape(_short(v.chat_title, 60))
        line = f"{n}. {escape(_short(v.text, TEXT_MAX))} — <i>{chat}</i>"
        if v.due_date is not None:
            line += f", срок {due_phrase(v.due_date, today)}"
        if v.status == "snoozed":
            line += " · отложено"
        lines.append(line)
    if not items:
        lines.append("Пусто.")
    numbers = [item_button(n, v.id, card) for n, v in enumerate(items, start=first)]
    prev_data = ListCb(tab=tab, page=page - 1, c=card).pack() if page > 0 else None
    has_next = (page + 1) * PAGE_SIZE < total
    next_data = ListCb(tab=tab, page=page + 1, c=card).pack() if has_next else None
    kb = [tabs, *_rows(numbers)]
    nav = _nav(prev_data, next_data)
    if nav:
        kb.append(nav)
    return Screen("\n".join(lines), kb)


def chats_list(chats: list[ChatView], total: int, page: int, query: str | None) -> Screen:
    head = f"Чаты по «{escape(query)}»" if query else "Чаты за 7 дней"
    lines = [f"<b>{head}</b> · {total}"]
    first = page * PAGE_SIZE + 1
    for n, c in enumerate(chats, start=first):
        mode = MODE_LABELS.get(c.mode, c.mode)
        line = f"{n}. {escape(_short(c.title, 60))} — {mode}"
        if c.messages_7d:
            line += f", {c.messages_7d} сообщ."
        lines.append(line)
    if not chats:
        lines.append("Ничего не нашла.")
    if query and total > len(chats):
        lines.append("Показаны первые; уточни поиск.")
    numbers = [
        Button(str(n), ChatCb(a="show", id=c.id, page=page).pack())
        for n, c in enumerate(chats, start=first)
    ]
    kb = _rows(numbers)
    if not query:
        prev_data = ChatCb(a="list", id=0, page=page - 1).pack() if page > 0 else None
        has_next = (page + 1) * PAGE_SIZE < total
        next_data = ChatCb(a="list", id=0, page=page + 1).pack() if has_next else None
        nav = _nav(prev_data, next_data)
        if nav:
            kb.append(nav)
    return Screen("\n".join(lines), kb)


def chat_card(c: ChatView, page: int = 0) -> Screen:
    kind = "личный чат" if c.kind == "private" else "группа"
    mode = MODE_LABELS.get(c.mode, c.mode)
    text = (
        f"<b>{escape(_short(c.title, 100))}</b> · {kind}\n"
        f"Режим: {mode}\n\n"
        "Выключенный чат я не читаю. Если включить его снова, прошлые сообщения не догружаются."
    )

    def b(text: str, mode_: str) -> Button:
        mark = "• " if c.mode == mode_ else ""
        return Button(mark + text, ChatCb(a=mode_, id=c.id, page=page).pack())

    if c.card_text:
        text += f"\n\n{escape(c.card_text)}"

    if c.kind == "private":
        modes = [b("Читать", "full"), b("Выключить", "off")]
    else:
        modes = [b("Всё", "full"), b("Только про меня", "mentions"), b("Выключить", "off")]
    back = Button("← К списку", ChatCb(a="list", id=0, page=page).pack())
    return Screen(text, [modes, [back]])


LABELS = {"important": "важный", "ignore": "игнорировать"}


def _days_ago(at: datetime, now: datetime, tz: ZoneInfo) -> str:
    days = (now.astimezone(tz).date() - at.astimezone(tz).date()).days
    if days <= 0:
        return "сегодня"
    if days == 1:
        return "вчера"
    return f"{days} дн. назад"


def _num(v: float) -> str:
    return str(round(v)) if v >= 1 else f"{v:.1f}".rstrip("0").rstrip(".")


def people_list(
    people: list[PersonView],
    total: int,
    page: int,
    query: str | None,
    now: datetime,
    tz: ZoneInfo,
) -> Screen:
    head = f"Люди по «{escape(query)}»" if query else "Важные люди"
    lines = [f"<b>{head}</b> · {total}"]
    first = page * PAGE_SIZE + 1
    for n, p in enumerate(people, start=first):
        line = f"{n}. {escape(_short(p.name, 60))} — "
        st = p.stats
        if st is None or st.last_contact_at is None:
            line += "нет статистики"
        else:
            line += f"{_days_ago(st.last_contact_at, now, tz)}, {st.msgs_30d} за 30 дн."
        lines.append(line)
    if not people:
        lines.append("Никого не нашла." if query else "Пока пусто: статистика ещё считается.")
    if query and total > len(people):
        lines.append("Показаны первые; уточни поиск.")
    if not query:
        lines.append("\nДругих — /people имя")
    numbers = [
        Button(str(n), PersonCb(a="show", id=p.chat_id, page=page).pack())
        for n, p in enumerate(people, start=first)
    ]
    kb = _rows(numbers)
    if not query:
        prev_data = PersonCb(a="list", id=0, page=page - 1).pack() if page > 0 else None
        has_next = (page + 1) * PAGE_SIZE < total
        next_data = PersonCb(a="list", id=0, page=page + 1).pack() if has_next else None
        nav = _nav(prev_data, next_data)
        if nav:
            kb.append(nav)
    return Screen("\n".join(lines), kb)


def _label_line(p: PersonView) -> str:
    if p.label in LABELS:
        return f"Метка: {LABELS[p.label]}"
    return "Метка: важный (по переписке)" if p.important_auto else "Метка: нет"


def _stats_lines(st: Stats | None, now: datetime, tz: ZoneInfo) -> list[str]:
    if st is None or st.last_contact_at is None:
        return ["Статистики пока нет."]
    local = st.last_contact_at.astimezone(tz)
    lines = [f"Последний контакт: {_days_ago(st.last_contact_at, now, tz)} ({local:%d.%m})"]
    if st.median_gap_days is not None:
        lines.append(f"Обычно: раз в {_num(st.median_gap_days)} дн.")
    lines.append(f"За 30 дн.: {st.msgs_30d} сообщ. (в среднем было {_num(st.msgs_prev90 / 3)})")
    year = f"За год: {st.msgs_365d} сообщ."
    if st.started_by_me is not None:
        year += f", начинаю я в {round(st.started_by_me * 100)}% разговоров"
    lines.append(year)
    return lines


def person_card(p: PersonView, now: datetime, tz: ZoneInfo, page: int = 0) -> Screen:
    head = f"<b>{escape(_short(p.name, 100))}</b>"
    if p.username:
        head += f" @{escape(p.username)}"
    lines = [head, _label_line(p), "", *_stats_lines(p.stats, now, tz), ""]
    if p.card_text and p.card_updated_at is not None:
        lines.append(f"<i>Карточка от {p.card_updated_at.astimezone(tz):%d.%m}</i>")
        lines.append(escape(p.card_text))
    else:
        lines.append("Карточки пока нет.")

    def b(text: str, action: str, active: bool) -> Button:
        return Button(
            ("• " if active else "") + text, PersonCb(a=action, id=p.chat_id, page=page).pack()
        )

    labels = [
        b("Важный", "important", p.label == "important"),
        b("Игнорировать", "ignore", p.label == "ignore"),
        b("Без метки", "clear", False),
    ]
    brief = Button("Справка", PersonCb(a="brief", id=p.chat_id, page=page).pack())
    back = Button("← Люди", PersonCb(a="list", id=0, page=page).pack())
    return Screen("\n".join(lines), [labels, [brief, back]])


BRIEF_ITEMS = 5
BRIEF_CARD_MAX = 1500
BRIEF_TEXT_MAX = 150
BRIEF_MAX = 4000  # лимит Telegram 4096 с запасом


def person_brief(b: PersonBrief, now: datetime, tz: ZoneInfo, page: int = 0) -> Screen:
    """Справка по человеку без модели: карточка, статистика, что висит, последнее."""
    p = b.person
    head = f"<b>{escape(_short(p.name, 100))}</b>"
    if p.username:
        head += f" @{escape(p.username)}"
    if p.important:
        head += " · важный"
    lines = [head, *_stats_lines(b.stats, now, tz), ""]
    if b.card_text:
        lines.append(escape(_short_keep_lines(b.card_text, BRIEF_CARD_MAX)))
    else:
        lines.append("Карточки пока нет.")
    today = now.astimezone(tz).date()
    if b.open_items:
        lines += ["", "<b>Висит</b>"]
        for i in b.open_items[:BRIEF_ITEMS]:
            label = TYPE_LABELS.get(i.type, i.type)
            line = f"• {escape(label)}: {escape(_short(i.text, TEXT_MAX))}"
            line += f" — {escape(_short(i.chat_title, 60))}"
            if i.due_date is not None:
                line += f", срок {due_phrase(i.due_date, today)}"
            lines.append(line)
        if len(b.open_items) > BRIEF_ITEMS:
            lines.append(f"…и ещё {len(b.open_items) - BRIEF_ITEMS}")
    recent: list[str] = []
    if b.recent:
        recent += ["", "<b>Последнее</b>"]
        for h in b.recent:
            day = f"{h.at.astimezone(tz):%d.%m}"
            title = escape(_short(h.chat_title, 60))
            place = (
                f'<a href="{escape(h.link)}">{title}</a>, {day}' if h.link else f"{day}, {title}"
            )
            recent.append(f"• {place}: {escape(_short(h.text, BRIEF_TEXT_MAX))}")
    # лимит Telegram 4096: лишнее «Последнее» убираем с конца, потом весь раздел
    while recent and len("\n".join(lines + recent)) > BRIEF_MAX:
        recent = recent[:-1] if len(recent) > 3 else []
    text = "\n".join(lines + recent)
    if len(text) > BRIEF_MAX:
        tail = "Справка не помещается в сообщение — открой человека в Mini App."
        text = "\n".join(lines[:3]) + "\n\n" + tail
    back = Button("← Люди", PersonCb(a="list", id=0, page=page).pack())
    return Screen(text, [[back]])


def who_choice(people: list[PersonRef], query: str) -> Screen:
    """/who нашёл несколько людей: номера → справка."""
    lines = [f"Нашла {len(people)} по «{escape(_short(query, 60))}». Кого показать?"]
    for n, p in enumerate(people, start=1):
        user = f" @{escape(p.username)}" if p.username else ""
        lines.append(f"{n}. {escape(_short(p.name, 60))}{user}")
    numbers = [
        Button(str(n), PersonCb(a="brief", id=p.id).pack()) for n, p in enumerate(people, start=1)
    ]
    return Screen("\n".join(lines), _rows(numbers))


_BEAT_NAMES = (("reader", "чтение переписки"), ("worker", "разбор и итоги"), ("bot", "бот"))
_INCIDENT_NAMES = {
    "reader_down": "reader не на связи",
    "worker_down": "worker не на связи",
    "bot_down": "бот не на связи",
    "backup_stale": "бэкап давно не проходил",
    "daily_report_failed": "итог дня не собирается",
    "worker_tick_failed": "worker падает",
    "people_stats_failed": "статистика людей не считается",
    "weekly_failed": "недельная сводка не собирается",
    "memory_failed": "карточки людей не обновляются",
    "signals_failed": "сигналы днём не отправляются",
}


def _ago(d: timedelta) -> str:
    seconds = max(int(d.total_seconds()), 0)
    if seconds < 120:
        return f"{seconds} с"
    minutes = seconds // 60
    if minutes < 120:
        return f"{minutes} мин"
    return f"{minutes // 60} ч"


def status_screen(
    st: StatusData,
    now: datetime,
    tz: ZoneInfo,
    stale: timedelta,
    daily_limit: Decimal,
    monthly_limit: Decimal,
    signal_limit: int | None = None,
) -> Screen:
    lines = ["<b>Статус</b>"]
    for name, about in _BEAT_NAMES:
        at = st.beats.get(name)
        if at is None:
            state = "нет данных"
        elif now - at > stale:
            state = f"⚠️ молчит {_ago(now - at)}"
        else:
            state = f"на связи ({_ago(now - at)} назад)"
        lines.append(f"{name} — {about}: {state}")
    last = st.last_message_at.astimezone(tz).strftime("%d.%m %H:%M") if st.last_message_at else "—"
    lines.append(f"Сообщений за час: {st.messages_hour}, последнее {last}")
    lines.append(f"История: загружена в {st.backfill_done} из {st.backfill_total} чатов")
    lines.append(f"Разбор: в очереди {st.queue}, сегодня разобрано {st.analyzed_today}")
    lines.append(
        f"Модель: ${st.spent_today:.2f} из ${daily_limit:.2f} сегодня, "
        f"${st.spent_month:.2f} из ${monthly_limit:.2f} за месяц"
    )
    backup = st.beats.get("backup")
    lines.append(
        "Бэкап: " + (backup.astimezone(tz).strftime("%d.%m %H:%M") if backup else "нет данных")
    )
    report = st.last_report_at.astimezone(tz).strftime("%d.%m %H:%M") if st.last_report_at else "—"
    lines.append(f"Последний итог дня: {report}")
    if signal_limit is not None:
        sg = st.signals
        line = (
            f"Сигналы сегодня: отправлено {sg.get('sent', 0)} из {signal_limit}, "
            f"ждут {sg.get('pending', 0)}, сверх лимита {sg.get('over_limit', 0)}"
        )
        if sg.get("failed"):
            line += f", ⚠️ не ушли {sg['failed']}"
        lines.append(line)
    h = st.hints
    confirmed = h.get("confirmed", 0)
    decided = confirmed + h.get("snoozed", 0) + h.get("cancelled", 0)
    share = f" ({confirmed * 100 // decided}%)" if decided else ""
    lines.append(
        f"Подсказки «похоже, сделано»: подтвердил {confirmed} из {decided}{share}, "
        f"отложил {h.get('snoozed', 0)}, отменил {h.get('cancelled', 0)}, "
        f"не тронуты {h.get('untouched', 0)}; "
        f"закрыл без подсказки {h.get('done_without_hint', 0)}"
    )
    if st.incidents:
        names = ", ".join(_INCIDENT_NAMES.get(k, k) for k in st.incidents)
        lines.append(f"⚠️ Проблемы: {names}")
    else:
        lines.append("Проблем нет")
    return Screen("\n".join(lines), [])
