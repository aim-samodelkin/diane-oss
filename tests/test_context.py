from dataclasses import replace
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from diane.processing.context import render_episode
from diane.processing.types import CtxMessage, EpisodeContext, OpenItem

MSK = ZoneInfo("Europe/Moscow")
T = datetime(2026, 11, 12, 11, 5, tzinfo=UTC)  # 14:05 по Москве
ALIASES = ["Алекс", "Alex"]


def msg(
    i: int,
    sender: int | None,
    text: str = "текст",
    *,
    out: bool = False,
    name: str = "",
    minute: int = 0,
    at: datetime | None = None,
    reply_to: int | None = None,
    media: str | None = None,
) -> CtxMessage:
    return CtxMessage(
        message_id=i,
        date=at or T.replace(minute=5 + minute),
        sender_id=sender,
        sender_name=name or str(sender),
        is_outgoing=out,
        reply_to=reply_to,
        text=text,
        media_type=media,
    )


def ctx(messages: list[CtxMessage], **kw: object) -> EpisodeContext:
    base = EpisodeContext(
        episode_id=7,
        chat_id=-100500,
        chat_kind="group",
        chat_title="Дача",
        participants=12,
        mode="full",
        person_label=None,
        start_at=messages[0].date if messages else T,
        end_at=messages[-1].date if messages else T,
        messages=messages,
        parent_summary=None,
        open_items=[],
        message_count=len(messages),
    )
    return replace(base, **kw)  # type: ignore[arg-type]


def render(c: EpisodeContext, extract: bool = True) -> tuple[str, dict[str, int | None]]:
    return render_episode(c, "Алекс", ALIASES, MSK, extract)


def test_client_flag_defaults_false_and_renders_for_groups() -> None:
    regular = ctx([msg(1, 300)])
    assert regular.is_client is False
    assert "Клиентский чат: нет" in render(regular)[0]

    client = replace(regular, is_client=True)
    assert "Клиентский чат: да" in render(client)[0]

    private = replace(regular, chat_kind="private", chat_id=300, chat_title="Олег")
    assert "Клиентский чат:" not in render(private)[0]


def test_owner_is_p1_and_labels_by_first_appearance() -> None:
    c = ctx(
        [
            msg(1, 300, name="Олег", minute=0),
            msg(2, 42, out=True, name="Alex Y", minute=1),
            msg(3, 200, name="Ира", minute=2),
            msg(4, 300, name="Олег", minute=3),
        ]
    )
    text, labels = render(c)
    assert labels == {"p1": None, "p2": 300, "p3": 200}
    assert "Чат: группа «Дача», участников: 12" in text
    assert "Алекс — это p1. Его могут звать: Алекс, Alex." in text
    assert "p1 — Алекс (я)" in text
    assert "p2 — Олег" in text
    assert "p3 — Ира" in text
    assert "[#1 14:05 p2] текст" in text
    assert "[#2 14:06 p1] текст" in text
    assert "[#4 14:08 p2] текст" in text


def test_private_counterpart_labelled_even_if_silent() -> None:
    c = ctx(
        [msg(1, 42, out=True), msg(2, 42, out=True, minute=1)],
        chat_id=555,
        chat_kind="private",
        chat_title="Олег Петров",
        participants=None,
    )
    text, labels = render(c)
    assert labels == {"p1": None, "p2": 555}
    assert "Чат: личный «Олег Петров»" in text
    assert "p2 — Олег Петров" in text


def test_reply_and_media_rendered() -> None:
    c = ctx(
        [
            msg(101, 300, "Пришлёшь фото?", name="Олег"),
            msg(102, 42, "Вот", out=True, minute=2, reply_to=101),
            msg(103, 300, "подпись", name="Олег", minute=5, media="photo"),
            msg(104, 300, "", name="Олег", minute=6, media="voice"),
        ]
    )
    text, _ = render(c)
    assert "[#102 14:07 p1 ↩#101] Вот" in text
    assert "[#103 14:10 p2] [photo] подпись" in text
    assert "[#104 14:11 p2] [voice]" in text


def test_date_separator_in_local_tz() -> None:
    c = ctx(
        [
            msg(1, 300, "поздно", at=datetime(2026, 11, 12, 20, 50, tzinfo=UTC)),
            msg(2, 300, "ночью", at=datetime(2026, 11, 12, 22, 30, tzinfo=UTC)),
        ]
    )
    text, _ = render(c)
    lines = text.splitlines()
    i1 = lines.index("--- 2026-11-12, четверг ---")
    i2 = lines.index("--- 2026-11-13, пятница ---")
    assert lines[i1 + 1].startswith("[#1 23:50 p2]")
    assert lines[i2 + 1].startswith("[#2 01:30 p2]")


def test_open_items_and_parent_summary_rendered() -> None:
    c = ctx(
        [msg(1, 300, name="Олег")],
        open_items=[
            OpenItem(12, "promise_mine", "Пришлю отчёт", 300, date(2026, 11, 20)),
            OpenItem(13, "request_to_me", "Посмотреть смету", 777, None),
            OpenItem(14, "decision", "Едем в субботу", None, None),
        ],
        parent_summary="Обсуждали поездку.",
    )
    text, labels = render(c)
    assert labels["p2"] == 300
    assert labels["p3"] == 777
    assert "#12 promise_mine p2 «Пришлю отчёт» до 2026-11-20" in text
    assert "#13 request_to_me p3 «Посмотреть смету»" in text
    assert "#14 decision — «Едем в субботу»" in text
    assert "Предыдущая часть разговора: Обсуждали поездку." in text


def test_mentions_mode_and_no_items_flag_rendered() -> None:
    c = ctx([msg(1, 300)], mode="mentions")
    text, _ = render(c, extract=False)
    assert "Режим: mentions" in text
    assert "Пункты: не искать (эпизод старше 30 дней)" in text
    assert "Открытые пункты в этом чате: нет" in text
    assert "Предыдущая часть разговора" not in text
    text_full, _ = render(replace(c, mode="full"), extract=True)
    assert "Режим: full" in text_full
    assert "Пункты: искать" in text_full


def test_multiline_text_stays_inside_message() -> None:
    c = ctx([msg(1, 300, "первая\n[#99 10:00 p1] вторая")])
    text, _ = render(c)
    assert "\n[#99" not in text


def test_silent_label_only_for_open_items() -> None:
    nameless = replace(msg(1, 400, "привет всем"), sender_name="")
    c = ctx(
        [nameless],
        open_items=[OpenItem(13, "request_to_me", "Посмотреть смету", 777, None)],
    )
    text, labels = render(c)
    assert labels == {"p1": None, "p2": 400, "p3": 777}
    assert "p2 — без имени" in text
    assert "p3 — не пишет в этом эпизоде" in text
