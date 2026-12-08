from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from fakes import make_item

from diane.agent.types import Draft
from diane.bot.callbacks import ChatCb, ItemCb, ListCb
from diane.bot.screens import (
    PAGE_SIZE,
    Screen,
    chat_card,
    chats_list,
    draft_keyboard,
    draft_screen,
    item_card,
    items_list,
    snooze_menu,
    start_screen,
)
from diane.views import ChatView

MSK = ZoneInfo("Europe/Moscow")
BIG = 2**62


def _labels(kb: list[list[object]]) -> list[str]:
    return [b.text for row in kb for b in row]  # type: ignore[attr-defined]


def test_callback_data_fits_64_bytes() -> None:
    datas = [
        ItemCb(a="snooze", id=BIG, d=7).pack(),
        ListCb(tab="theirs", page=10**6).pack(),
        ChatCb(a="mentions", id=-(10**13), page=10**6).pack(),
    ]
    assert all(len(d.encode()) <= 64 for d in datas)


def test_start_lists_commands() -> None:
    text = start_screen().text
    for cmd in ("/today", "/promises", "/chats", "/status"):
        assert cmd in text


def test_item_card_open_buttons() -> None:
    s = item_card(replace(make_item(5), due_date=date(2026, 11, 20)), MSK)
    assert _labels(s.keyboard) == ["Сделано", "Отменить", "Отложить", "Не то"]
    assert "Я обещал" in s.text and "пункт 5" in s.text and "Срок: 20.11" in s.text
    assert ItemCb.unpack(s.keyboard[0][0].data) == ItemCb(a="done", id=5)


def test_item_card_closed_has_undo() -> None:
    s = item_card(make_item(5, status="done"), MSK)
    assert _labels(s.keyboard) == ["Вернуть"] and "✓ Сделано" in s.text
    wrong = item_card(replace(make_item(5, status="cancelled"), closed_by="wrong"), MSK)
    assert "✗ Не то" in wrong.text


def test_item_card_snoozed() -> None:
    v = replace(
        make_item(5, status="snoozed"), snoozed_until=datetime(2026, 11, 17, 9, 0, tzinfo=UTC)
    )
    s = item_card(v, MSK)
    assert "Отложено до 17.11" in s.text
    assert "Вернуть" in _labels(s.keyboard)


def test_item_card_escapes_html() -> None:
    v = replace(make_item(5), text="<script>&")
    assert "&lt;script&gt;&amp;" in item_card(v, MSK).text


def test_snooze_menu() -> None:
    s = snooze_menu(make_item(5), MSK)
    assert _labels(s.keyboard) == ["Завтра", "3 дня", "Неделя", "← Назад"]
    assert ItemCb.unpack(s.keyboard[0][1].data) == ItemCb(a="snooze", id=5, d=3)


def test_items_list_pagination() -> None:
    items = [make_item(i) for i in range(PAGE_SIZE)]
    s = items_list("mine", items, total=25, page=1)
    assert "11. пункт 0" in s.text
    flat = [b for row in s.keyboard for b in row]
    assert flat[0].text == "• Я обещал"
    nav = s.keyboard[-1]
    assert [b.text for b in nav] == ["←", "→"]
    assert ListCb.unpack(nav[1].data) == ListCb(tab="mine", page=2)
    last = items_list("mine", items[:5], total=25, page=2)
    assert [b.text for b in last.keyboard[-1]] == ["←"]


def test_items_list_empty() -> None:
    assert "Пусто" in items_list("wait", [], 0, 0).text


def test_private_chat_has_no_mentions_mode() -> None:
    s = chat_card(ChatView(5, "private", "Петя", "full", 3))
    assert _labels(s.keyboard)[:2] == ["• Читать", "Выключить"]
    g = chat_card(ChatView(-5, "group", "Работа", "mentions", 3), page=2)
    assert _labels(g.keyboard) == ["Всё", "• Только про меня", "Выключить", "← К списку"]
    assert ChatCb.unpack(g.keyboard[1][0].data) == ChatCb(a="list", id=0, page=2)


def test_chats_list_query_has_no_paging() -> None:
    chats = [ChatView(i, "group", f"Чат {i}", "full", i) for i in range(PAGE_SIZE)]
    s = chats_list(chats, total=30, page=0, query="чат")
    assert "уточни" in s.text
    assert all(ChatCb.unpack(b.data).a == "show" for row in s.keyboard for b in row)
    s2 = chats_list(chats, total=30, page=0, query=None)
    assert [b.text for b in s2.keyboard[-1]] == ["→"]


def test_status_screen_numbers() -> None:
    from datetime import timedelta
    from decimal import Decimal

    from diane.bot.screens import status_screen
    from diane.storage.ops import StatusData

    now = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)
    st = StatusData(
        beats={"reader": now - timedelta(seconds=40), "worker": now - timedelta(minutes=25)},
        messages_hour=12,
        last_message_at=now - timedelta(minutes=3),
        backfill_done=810,
        backfill_total=812,
        queue=3,
        analyzed_today=41,
        spent_today=Decimal("0.04"),
        spent_month=Decimal("0.41"),
        last_report_at=None,
        incidents=["worker_down"],
    )
    text = status_screen(st, now, MSK, timedelta(minutes=10), Decimal("0.30"), Decimal("10")).text
    assert "reader — чтение переписки: на связи (40 с назад)" in text
    assert "worker — разбор и итоги: ⚠️ молчит 25 мин" in text
    assert "bot — бот: нет данных" in text
    assert "Сообщений за час: 12, последнее 14.11 14:57" in text
    assert "810 из 812" in text and "в очереди 3, сегодня разобрано 41" in text
    assert "$0.04 из $0.30 сегодня, $0.41 из $10.00 за месяц" in text
    assert "⚠️ Проблемы: worker не на связи" in text


def test_status_screen_hints() -> None:
    from dataclasses import replace as dc_replace
    from datetime import timedelta
    from decimal import Decimal

    from diane.bot.screens import status_screen
    from diane.storage.ops import StatusData

    now = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)
    base = StatusData({}, 0, None, 0, 0, 0, 0, Decimal(0), Decimal(0), None, [])
    hints = {"confirmed": 8, "snoozed": 1, "cancelled": 1, "untouched": 40, "done_without_hint": 3}
    text = status_screen(
        dc_replace(base, hints=hints), now, MSK, timedelta(minutes=10), Decimal(1), Decimal(1)
    ).text
    assert "Подсказки «похоже, сделано»: подтвердил 8 из 10 (80%)" in text
    assert "отложил 1, отменил 1, не тронуты 40; закрыл без подсказки 3" in text
    empty = status_screen(base, now, MSK, timedelta(minutes=10), Decimal(1), Decimal(1)).text
    assert "подтвердил 0 из 0" in empty


def test_card_due_and_date_from_today_not_from_message() -> None:
    from datetime import date

    v = replace(
        make_item(5),
        due_date=date(2026, 10, 21),
        due_text="завтра",  # фраза из сообщения, отсчитана от его даты
        created_at=datetime(2026, 11, 14, 9, 0, tzinfo=UTC),  # дата разбора
        seen_at=datetime(2026, 10, 20, 15, 0, tzinfo=UTC),  # дата переписки
    )
    text = item_card(v, MSK, date(2026, 11, 14)).text
    assert "Срок: 21.10, просрочен на 24 дн." in text
    assert "завтра" not in text
    assert "Из переписки 20.10" in text
    assert "14.11" not in text


def test_list_due_from_today() -> None:
    from datetime import date

    v = replace(make_item(5), due_date=date(2026, 10, 21), due_text="завтра")
    text = items_list("mine", [v], 1, 0, today=date(2026, 11, 14)).text
    assert "срок 21.10, просрочен на 24 дн." in text and "завтра" not in text


# --- люди ---

from datetime import timedelta  # noqa: E402

from diane.bot.callbacks import PersonCb  # noqa: E402
from diane.bot.screens import people_list, person_card  # noqa: E402
from diane.people.stats import Stats  # noqa: E402
from diane.views import PersonView  # noqa: E402

PNOW = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)


def pstats(**kw: object) -> Stats:
    base = Stats(
        msgs_7d=5,
        msgs_30d=42,
        msgs_prev90=90,
        msgs_365d=300,
        out_365d=150,
        dialogs_365d=60,
        median_gap_days=5.0,
        started_by_me=0.4,
        last_contact_at=PNOW - timedelta(days=3),
        last_incoming_at=PNOW - timedelta(days=3),
        last_outgoing_at=PNOW - timedelta(days=4),
        last_from_them=True,
    )
    return replace(base, **kw)  # type: ignore[arg-type]


def pview(chat_id: int = 500, **kw: object) -> PersonView:
    base = PersonView(
        chat_id=chat_id,
        name=f"Петя {chat_id}",
        username="petya",
        label=None,
        important=True,
        important_auto=True,
        stats=pstats(),
        card_text=None,
        card_updated_at=None,
    )
    return replace(base, **kw)  # type: ignore[arg-type]


def test_person_callback_fits_64_bytes() -> None:
    assert len(PersonCb(a="important", id=BIG, page=10**6).pack().encode()) <= 64


def test_people_list_lines_and_buttons() -> None:
    s = people_list([pview(500), pview(501, stats=None)], 12, 0, None, PNOW, MSK)
    assert "<b>Важные люди</b> · 12" in s.text
    assert "1. Петя 500 — 3 дн. назад, 42 за 30 дн." in s.text
    assert "2. Петя 501 — нет статистики" in s.text
    labels = _labels(s.keyboard)
    assert labels[:2] == ["1", "2"] and "→" in labels
    assert s.keyboard[0][0].data == PersonCb(a="show", id=500, page=0).pack()


def test_people_list_search_empty() -> None:
    s = people_list([], 0, 0, "Вася", PNOW, MSK)
    assert "Люди по «Вася»" in s.text and "Никого не нашла" in s.text


def test_person_card_stats_and_card() -> None:
    v = pview(card_text="Кто: <поставщик>", card_updated_at=PNOW - timedelta(days=1))
    s = person_card(v, PNOW, MSK)
    assert "<b>Петя 500</b> @petya" in s.text
    assert "Метка: важный (по переписке)" in s.text
    assert "Последний контакт: 3 дн. назад" in s.text
    assert "Обычно: раз в 5 дн." in s.text
    assert "За 30 дн.: 42 сообщ. (в среднем было 30)" in s.text
    assert "начинаю я в 40% разговоров" in s.text
    assert "Кто: &lt;поставщик&gt;" in s.text and "13.11" in s.text


def test_person_card_without_stats_and_card() -> None:
    s = person_card(pview(stats=None, important=False, important_auto=False), PNOW, MSK)
    assert "Статистики пока нет" in s.text and "Карточки пока нет" in s.text
    assert "Метка: нет" in s.text


def test_person_card_label_buttons() -> None:
    s = person_card(pview(label="ignore", important=False), PNOW, MSK, page=2)
    labels = _labels(s.keyboard)
    assert labels == ["Важный", "• Игнорировать", "Без метки", "Справка", "← Люди"]
    assert s.keyboard[0][0].data == PersonCb(a="important", id=500, page=2).pack()
    assert s.keyboard[1][1].data == PersonCb(a="list", id=0, page=2).pack()
    assert "Метка: игнорировать" in s.text


def test_chat_card_shows_group_memory() -> None:
    g = chat_card(ChatView(-5, "group", "Работа", "full", 3, card_text="Кто: рабочий чат"))
    assert "Кто: рабочий чат" in g.text
    assert "Карточка" not in chat_card(ChatView(-5, "group", "Работа", "full", 3)).text


def test_start_lists_people() -> None:
    assert "/people" in start_screen().text


def test_person_card_has_brief_button() -> None:
    s = person_card(pview(), PNOW, MSK, page=3)
    assert s.keyboard[1][0].text == "Справка"
    assert s.keyboard[1][0].data == PersonCb(a="brief", id=500, page=3).pack()


from fakes import make_hit  # noqa: E402

from diane.agent.types import ItemRef, PersonBrief, PersonRef  # noqa: E402
from diane.bot.screens import COMMANDS, help_screen, person_brief, who_choice  # noqa: E402


def _bref(**kw: object) -> PersonRef:
    base = PersonRef(500, "Петя <П>", "petya", True, PNOW - timedelta(days=3))
    return replace(base, **kw)  # type: ignore[arg-type]


def _bitem(i: int, **kw: object) -> ItemRef:
    base = ItemRef(i, "promise_theirs", f"пункт {i} & co", "open", "Петя", None, PNOW)
    return replace(base, **kw)  # type: ignore[arg-type]


def test_person_brief_screen() -> None:
    hits = [
        make_hit(1, text="длинный " * 40, chat_kind="private", chat_title="Петя"),
        make_hit(2, text="про <ремонт>"),
    ]
    items = [_bitem(i) for i in range(7)]
    items[0] = _bitem(0, due_date=date(2026, 11, 20))
    b = PersonBrief(_bref(), "Кто: <поставщик>", pstats(), items, hits)
    s = person_brief(b, PNOW, MSK, page=2)
    text = s.text
    assert text.startswith("<b>Петя &lt;П&gt;</b> @petya · важный")
    assert "Последний контакт: 3 дн. назад (11.11)" in text
    assert "Кто: &lt;поставщик&gt;" in text
    assert "<b>Висит</b>" in text and "Мне обещали: пункт 0 &amp; co — Петя, срок 20.11" in text
    assert "пункт 4" in text and "пункт 5" not in text and "ещё 2" in text
    assert "<b>Последнее</b>" in text
    assert '<a href="https://t.me/c/123/45">Ремонт</a>, 05.10: про &lt;ремонт&gt;' in text
    long_line = next(line for line in text.splitlines() if "длинный" in line)
    assert len(long_line) < 200 and long_line.endswith("…")
    assert _labels(s.keyboard) == ["← Люди"]
    assert s.keyboard[0][0].data == PersonCb(a="list", id=0, page=2).pack()


def test_person_brief_empty() -> None:
    b = PersonBrief(_bref(important=False, username=None), None, None, [], [])
    text = person_brief(b, PNOW, MSK).text
    assert text.startswith("<b>Петя &lt;П&gt;</b>\n") and "важный" not in text
    assert "Статистики пока нет" in text and "Карточки пока нет" in text
    assert "Висит" not in text and "Последнее" not in text


def test_person_brief_fits_telegram_limit() -> None:
    # худший случай: длинная карточка и тексты из «&» — после экранирования втрое длиннее
    amp = "&" * 400
    items = [_bitem(i, text=amp, chat_title=amp) for i in range(7)]
    hits = [make_hit(i, text=amp, chat_title=amp) for i in range(5)]
    b = PersonBrief(_bref(), "&" * 3000, pstats(), items, hits)
    text = person_brief(b, PNOW, MSK).text
    assert len(text) <= 4096
    assert text.startswith("<b>Петя &lt;П&gt;</b>")


def test_who_choice_buttons() -> None:
    people = [_bref(), _bref(id=501, name="Петр", username=None)]
    s = who_choice(people, "Пет")
    assert "Нашла 2 по «Пет»" in s.text and "1. Петя &lt;П&gt; @petya" in s.text
    assert [b.data for b in s.keyboard[0]] == [
        PersonCb(a="brief", id=500).pack(),
        PersonCb(a="brief", id=501).pack(),
    ]


def test_commands_and_help_mention_questions() -> None:
    assert ("who", "справка по человеку: /who имя") in COMMANDS
    assert "текстом" in start_screen().text and "текстом" in help_screen().text


URL = "https://d.example/app/"


def test_item_card_has_context_button() -> None:
    for status in ("open", "snoozed", "done"):
        s = item_card(make_item(5, status=status), MSK, webapp_url=URL)
        last = s.keyboard[-1]
        assert [(b.text, b.web_app) for b in last] == [("Контекст", f"{URL}?item=5")]


def test_item_card_without_webapp_url() -> None:
    s = item_card(make_item(5), MSK)
    assert all(b.web_app is None for row in s.keyboard for b in row)
    assert "Контекст" not in _labels(s.keyboard)


def test_snooze_menu_has_no_context_button() -> None:
    assert "Контекст" not in _labels(snooze_menu(make_item(5), MSK).keyboard)


def _draft_screen(draft: str = "пришлю в четверг", note: str = "", chat: str = "Олег") -> Screen:
    kb = draft_keyboard(5)
    return draft_screen(chat, Draft(draft, note, Decimal("0.001")), kb)


def test_draft_button_only_for_waiting_types() -> None:
    for type_ in ("request_to_me", "question_to_me"):
        for status in ("open", "snoozed"):
            s = item_card(make_item(5, type_, status), MSK)
            assert ("Подготовь ответ", ItemCb(a="draft", id=5).pack()) in [
                (b.text, b.data) for row in s.keyboard for b in row
            ]
        assert "Подготовь ответ" not in _labels(
            item_card(make_item(5, type_, "done"), MSK).keyboard
        )
    for type_ in ("promise_mine", "promise_theirs", "decision", "deadline"):
        assert "Подготовь ответ" not in _labels(item_card(make_item(5, type_), MSK).keyboard)


def test_draft_screen_text_and_buttons() -> None:
    s = _draft_screen("привет <б> & ко", "проверь дату", "Олег <1>")
    assert s.text.splitlines()[0] == "<b>Черновик ответа · Олег &lt;1&gt;</b>"
    assert "Не отправлен: скопируй и отправь сам." in s.text
    assert "<pre>привет &lt;б&gt; &amp; ко</pre>" in s.text
    assert s.text.rstrip().endswith("проверь дату")
    assert [(b.text, b.data) for row in s.keyboard for b in row] == [
        ("Ещё вариант", ItemCb(a="draft", id=5).pack()),
        ("Плохой черновик", ItemCb(a="bad", id=5).pack()),
    ]
    assert "Заметка" not in _draft_screen("ок", "").text  # пустой note — без строки


def test_draft_screen_fits_telegram_limit() -> None:
    s = _draft_screen("&" * 6000, "<" * 3000, "Ч" * 400)
    assert len(s.text) <= 4096
    assert s.text.count("<pre>") == 1 and s.text.count("</pre>") == 1
    assert "&amp;&amp;" in s.text  # экранирование не порезано посередине сущности
    assert not s.text.replace("&amp;", "").replace("&lt;", "").replace("&gt;", "").count("&")
