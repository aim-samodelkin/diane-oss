import re
from dataclasses import replace
from datetime import UTC, date, datetime
from html import unescape
from zoneinfo import ZoneInfo

from fakes import make_item

from diane.bot.callbacks import AlertCb, ItemCb
from diane.bot.screens import signal_card, signal_snooze_menu, status_screen
from diane.storage.ops import StatusData
from diane.views import SignalView

MSK = ZoneInfo("Europe/Moscow")
END = datetime(2026, 11, 15, 11, 20, tzinfo=UTC)  # 14:20 МСК
TODAY = date(2026, 11, 15)


def _signal(**kw: object) -> SignalView:
    base: dict[str, object] = {
        "alert_id": 7,
        "chat_title": "Петя",
        "summary": "Петя просит прислать договор до вечера",
        "reason": "просьба с крайним сроком",
        "end_at": END,
        "items": [make_item(10, "request_to_me")],
        "reaction": None,
    }
    return SignalView(**(base | kw))  # type: ignore[arg-type]


def _flat(kb: list[list[object]]) -> list[tuple[str, str]]:
    return [(b.text, b.data) for row in kb for b in row]  # type: ignore[attr-defined]


def test_alert_callback_fits_64_bytes() -> None:
    assert len(AlertCb(a="snooze", id=2**62, d=7).pack().encode()) <= 64


def test_signal_card_with_one_item() -> None:
    s = signal_card(_signal(), MSK, TODAY)
    lines = s.text.split("\n")
    assert lines[0] == "⚡ <b>Важное</b> · Петя"
    assert "Петя просит прислать договор до вечера" in s.text
    assert "<i>просьба с крайним сроком</i>" in s.text
    assert "Последнее сообщение в 14:20" in s.text
    assert "<b>Просят меня</b>" in s.text and "пункт 10" in s.text
    buttons = _flat(s.keyboard)
    labels = [t for t, _ in buttons]
    assert labels == ["Сделано", "Отменить", "Отложить", "Не то", "Важно", "Не важно"]
    assert AlertCb.unpack(buttons[0][1]) == AlertCb(a="done", id=7)
    assert AlertCb.unpack(buttons[5][1]) == AlertCb(a="down", id=7)


def test_signal_card_older_day_shows_date() -> None:
    s = signal_card(_signal(), MSK, date(2026, 11, 16))
    assert "Последнее сообщение 15.11 в 14:20" in s.text


def test_signal_card_without_items() -> None:
    s = signal_card(_signal(items=[]), MSK, TODAY)
    assert [t for t, _ in _flat(s.keyboard)] == ["Важно", "Не важно"]
    assert "Просят" not in s.text


def test_signal_card_other_items_open_item_cards() -> None:
    items = [make_item(10, "request_to_me"), make_item(11), make_item(12, "decision")]
    s = signal_card(_signal(items=items), MSK, TODAY)
    assert "Ещё в этом разговоре: 2" in s.text
    numbers = [(t, d) for t, d in _flat(s.keyboard) if t in ("2", "3")]
    assert [ItemCb.unpack(d) for _, d in numbers] == [
        ItemCb(a="show", id=11),
        ItemCb(a="show", id=12),
    ]


def test_signal_card_closed_item_and_reaction() -> None:
    v = _signal(items=[make_item(10, status="done")], reaction="not_important")
    s = signal_card(v, MSK, TODAY)
    assert "✓ Сделано" in s.text
    assert [t for t, _ in _flat(s.keyboard)] == ["Вернуть", "Важно", "• Не важно"]


def test_signal_card_snoozed_item() -> None:
    item = replace(make_item(10), status="snoozed", snoozed_until=END)
    s = signal_card(_signal(items=[item]), MSK, TODAY)
    labels = [t for t, _ in _flat(s.keyboard)]
    assert labels[:4] == ["Сделано", "Отменить", "Отложить ещё", "Вернуть"]


def test_signal_card_escapes_and_fits() -> None:
    v = _signal(
        chat_title="<b>чат</b>" * 50,
        summary="<script>" * 1000,
        reason="&" * 1000,
        items=[replace(make_item(10), text="<i>" * 2000)],
    )
    s = signal_card(v, MSK, TODAY)
    assert "<script>" not in s.text and "&lt;script&gt;" in s.text
    # Telegram считает 4096 символов после разбора HTML
    assert len(unescape(re.sub(r"<[^>]+>", "", s.text))) <= 4096


def test_signal_snooze_menu() -> None:
    s = signal_snooze_menu(_signal(), MSK, TODAY)
    assert s.text.endswith("Отложить на сколько?")
    datas = [AlertCb.unpack(d) for _, d in _flat(s.keyboard)]
    assert [(c.a, c.d) for c in datas] == [("snooze", 1), ("snooze", 3), ("snooze", 7), ("back", 0)]


def test_status_screen_signals_line() -> None:
    from datetime import timedelta
    from decimal import Decimal

    st = StatusData(
        beats={},
        messages_hour=0,
        last_message_at=None,
        backfill_done=0,
        backfill_total=0,
        queue=0,
        analyzed_today=0,
        spent_today=Decimal(0),
        spent_month=Decimal(0),
        last_report_at=None,
        incidents=["signals_failed"],
        signals={"sent": 2, "pending": 1, "over_limit": 3, "failed": 1},
    )
    s = status_screen(
        st, END, MSK, timedelta(minutes=10), Decimal("0.3"), Decimal("10"), signal_limit=5
    )
    assert "Сигналы сегодня: отправлено 2 из 5, ждут 1, сверх лимита 3, ⚠️ не ушли 1" in s.text
    assert "сигналы днём не отправляются" in s.text


def test_signal_card_context_button_for_main_item() -> None:
    items = [make_item(10, "request_to_me"), make_item(11)]
    s = signal_card(_signal(items=items), MSK, TODAY, "https://d.example/app/")
    ctx = [b for row in s.keyboard for b in row if b.text == "Контекст"]
    assert len(ctx) == 1 and ctx[0].web_app == "https://d.example/app/?item=10"
    assert all(
        b.text != "Контекст" for row in signal_card(_signal(), MSK, TODAY).keyboard for b in row
    )
    no_items = signal_card(_signal(items=[]), MSK, TODAY, "https://d.example/app/")
    assert all(b.text != "Контекст" for row in no_items.keyboard for b in row)
