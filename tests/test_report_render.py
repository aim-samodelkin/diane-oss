from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from diane.bot.callbacks import ItemCb
from diane.reports.render import ReportData, render
from diane.reports.template import load_template
from diane.views import ItemView, StaleItem

MSK = ZoneInfo("Europe/Moscow")
START = datetime(2026, 11, 13, 18, 0, tzinfo=UTC)
END = datetime(2026, 11, 14, 18, 0, tzinfo=UTC)
TPL = load_template(Path("prompts/daily_report.yaml"))


def _item(i: int, type_: str = "promise_mine", text: str | None = None) -> ItemView:
    return ItemView(
        id=i,
        type=type_,
        text=text or f"пункт {i}",
        status="open",
        chat_id=-1,
        chat_title="Петя",
        created_at=END,
        due_date=None,
        due_text=None,
        snoozed_until=None,
        suggested_done=False,
    )


def _data(**kw: object) -> ReportData:
    base = ReportData(
        kind="daily",
        start=START,
        end=END,
        tz=MSK,
        highlights=[],
        new_items=[],
        stale=[],
        open_count=7,
        episodes=3,
    )
    return replace(base, **kw)  # type: ignore[arg-type]


def test_title_has_date() -> None:
    r = render(TPL, _data(highlights=["Петя: поставка 20-го"]))
    assert r.text.startswith("<b>Итог дня, 14 ноября</b>")


def test_sections_numbered_through() -> None:
    items = [_item(10), _item(11), _item(12, "promise_theirs")]
    r = render(TPL, _data(new_items=items))
    assert "1. пункт 10" in r.text and "2. пункт 11" in r.text and "3. пункт 12" in r.text
    assert r.text.index("Я обещал") < r.text.index("Мне обещали")
    assert r.item_ids == [10, 11, 12]
    flat = [b for row in r.keyboard for b in row]
    assert [b.text for b in flat] == ["1", "2", "3"]
    assert ItemCb.unpack(flat[2].data) == ItemCb(a="show", id=12)


def test_waiting_section_joins_requests_and_questions() -> None:
    r = render(TPL, _data(new_items=[_item(1, "request_to_me"), _item(2, "question_to_me")]))
    assert r.text.count("Ждут меня") == 1
    assert r.item_ids == [1, 2]


def test_stale_reasons_shown() -> None:
    overdue = replace(_item(5), due_date=date(2026, 11, 12))
    r = render(
        TPL,
        _data(
            new_items=[_item(1)],
            stale=[StaleItem(overdue, "overdue"), StaleItem(_item(6), "done_hint")],
        ),
    )
    assert "Висит" in r.text and "похоже, уже сделано" in r.text
    assert "срок 12.11, просрочен на 2 дн." in r.text
    assert r.item_ids == [1, 5, 6]


def test_empty_sections_dropped() -> None:
    r = render(TPL, _data(new_items=[_item(1)]))
    assert "Мне обещали" not in r.text and "Висит" not in r.text and "Главное" not in r.text


def test_empty_day_uses_template_text() -> None:
    r = render(TPL, _data())
    assert TPL.empty in r.text
    assert r.keyboard == [] and r.item_ids == []
    assert r.empty


def test_html_escaped() -> None:
    r = render(TPL, _data(new_items=[_item(1, text="<b>x</b> & y")], highlights=["a<b"]))
    assert "&lt;b&gt;x&lt;/b&gt; &amp; y" in r.text
    assert "a&lt;b" in r.text


def test_section_limit_tail() -> None:
    r = render(TPL, _data(new_items=[_item(i) for i in range(20)]))
    assert len(r.item_ids) == TPL.section_limit
    assert "…и ещё 5" in r.text


def test_render_fits_telegram_limit() -> None:
    items = [_item(i, t, "ж" * 300) for i in range(15) for t in ("promise_mine",)]
    items += [_item(100 + i, "promise_theirs", "ж" * 300) for i in range(15)]
    items += [_item(200 + i, "request_to_me", "ж" * 300) for i in range(15)]
    stale = [StaleItem(_item(300 + i, text="ж" * 300), "overdue") for i in range(10)]
    r = render(TPL, _data(new_items=items, stale=stale, highlights=["х" * 300] * 5))
    assert len(r.text) <= 4000
    assert sum(len(row) for row in r.keyboard) == len(r.item_ids)
    assert "…и ещё" in r.text


def test_keyboard_rows_of_eight() -> None:
    r = render(TPL, _data(new_items=[_item(i) for i in range(10)]))
    assert [len(row) for row in r.keyboard] == [8, 2]


def test_today_title() -> None:
    r = render(TPL, _data(kind="today", highlights=["x"]))
    assert r.text.startswith("<b>С 13.11 21:00 до сейчас</b>")


def test_template_change_changes_title(tmp_path: Path) -> None:
    text = Path("prompts/daily_report.yaml").read_text(encoding="utf-8")
    p = tmp_path / "t.yaml"
    p.write_text(text.replace("Итог дня, {date}", "Вечер {date}"), encoding="utf-8")
    r = render(load_template(p), _data(highlights=["x"]))
    assert r.text.startswith("<b>Вечер 14 ноября</b>")


def test_report_has_open_app_button() -> None:
    d = _data(new_items=[_item(1)])
    r = render(TPL, d, webapp_url="https://d/app/")
    assert [(b.text, b.web_app) for b in r.keyboard[-1]] == [("Открыть Дайану", "https://d/app/")]
    assert r.item_ids == [1]
    assert all(b.web_app is None for row in render(TPL, d).keyboard for b in row)


def test_empty_report_has_no_buttons_even_with_webapp() -> None:
    assert render(TPL, _data(), webapp_url="https://d/app/").keyboard == []
