import json
from dataclasses import replace
from datetime import UTC, date, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from diane.processing.rules import dedup_key, importance_floor, plan_items, skip_reason
from diane.processing.schema import EpisodeAnalysis, strict_schema
from diane.processing.types import CtxMessage, EpisodeContext, OpenItem

T = datetime(2026, 11, 12, 11, 0, tzinfo=UTC)
ALIASES = ["Алекс", "Alex"]
URGENT = ["срочно", "asap", "горит"]


def msg(
    i: int,
    sender: int | None = 300,
    text: str = "обычный текст сообщения",
    *,
    out: bool = False,
    reply_to: int | None = None,
    media: str | None = None,
) -> CtxMessage:
    return CtxMessage(i, T, 42 if out else sender, "x", out, reply_to, text, media)


def ctx(messages: list[CtxMessage], **kw: Any) -> EpisodeContext:
    base = EpisodeContext(
        episode_id=7,
        chat_id=555,
        chat_kind="private",
        chat_title="Олег",
        participants=None,
        mode="full",
        person_label=None,
        start_at=T,
        end_at=T,
        messages=messages,
        parent_summary=None,
        open_items=[],
        message_count=len(messages),
    )
    return replace(base, **kw)


def analysis(**kw: Any) -> EpisodeAnalysis:
    data: dict[str, Any] = {
        "summary": "Кратко.",
        "topics": [],
        "entities": [],
        "importance": 1,
        "importance_reason": "обычное",
        "items": [],
        "done_items": [],
    }
    data.update(kw)
    return EpisodeAnalysis.model_validate(data)


def item(type_: str = "promise_mine", text: str = "Пришлю договор", **kw: Any) -> dict[str, Any]:
    d: dict[str, Any] = {
        "type": type_,
        "text": text,
        "person": "p2",
        "due": None,
        "due_text": None,
        "source": None,
        "same_as": None,
    }
    d.update(kw)
    return d


LABELS: dict[str, int | None] = {"p1": None, "p2": 555}


def test_skip_off_ignored_trivial() -> None:
    assert skip_reason(ctx([msg(1)], mode="off"), 15) == "mode_off"
    assert skip_reason(ctx([msg(1)], person_label="ignore"), 15) == "ignored_person"
    # метка ignore у человека не действует на группу
    assert skip_reason(ctx([msg(1)], chat_kind="group", person_label="ignore"), 15) is None
    assert skip_reason(ctx([msg(1, text="ок"), msg(2, text=" да ")]), 15) == "trivial"
    assert skip_reason(ctx([]), 15) == "trivial"
    assert skip_reason(ctx([msg(1)]), 15) is None


def test_media_only_not_trivial() -> None:
    assert skip_reason(ctx([msg(1, text="", media="photo")]), 15) is None


def test_importance_floor_important_person_and_urgent_word() -> None:
    assert importance_floor(ctx([msg(1)], person_label="important"), ALIASES, URGENT) == 2
    assert importance_floor(ctx([msg(1, text="Нужно СРОЧНО!")]), ALIASES, URGENT) == 2
    # срочность в сообщении самого Алекса не поднимает важность
    assert importance_floor(ctx([msg(1, text="срочно", out=True)]), ALIASES, URGENT) == 0
    # «горит» не находится внутри другого слова
    assert importance_floor(ctx([msg(1, text="он говорит")]), ALIASES, URGENT) == 0
    assert importance_floor(ctx([msg(1)]), ALIASES, URGENT) == 0


def test_importance_floor_reply_to_owner_in_group() -> None:
    group = {"chat_kind": "group", "chat_id": -100500}
    reply = ctx([msg(1, out=True), msg(2, reply_to=1)], **group)
    assert importance_floor(reply, ALIASES, URGENT) == 1
    mention = ctx([msg(1, text="Алексу это интересно")], **group)
    assert importance_floor(mention, ALIASES, URGENT) == 1
    other = ctx([msg(1, sender=300), msg(2, sender=200, reply_to=1)], **group)
    assert importance_floor(other, ALIASES, URGENT) == 0
    # Samsung — не упоминание Alex
    assert importance_floor(ctx([msg(1, text="купил Samsung")], **group), ALIASES, URGENT) == 0


def test_dedup_key_normalizes() -> None:
    a = dedup_key("Пришлю ДОГОВОР, ёлки!", 5)
    b = dedup_key("  пришлю   договор елки ", 5)
    assert a == b == "пришлю договор елки|5"
    assert dedup_key("Пришлю договор", 5) != dedup_key("Пришлю договор", 6)
    assert dedup_key("Пришлю договор", None) == "пришлю договор|"
    assert len(dedup_key("а" * 300, 1)) == 120 + len("|1")


def test_plan_items_drops_all_when_too_old() -> None:
    a = analysis(items=[item()], done_items=[12])
    c = ctx([msg(1)], open_items=[OpenItem(12, "promise_mine", "x", 555, None)])
    plan = plan_items(a, c, LABELS, extract=False)
    assert plan.new == [] and plan.seen_ids == [] and plan.done_hint_ids == []


def test_same_as_marks_seen_not_new() -> None:
    open_items = [OpenItem(12, "promise_mine", "Пришлю договор", 555, None)]
    a = analysis(
        items=[item(text="да, пришлю", same_as=12), item(text="Новое", same_as=99)],
    )
    plan = plan_items(a, ctx([msg(1)], open_items=open_items), LABELS, extract=True)
    assert plan.seen_ids == [12]
    assert [n.text for n in plan.new] == ["Новое"]


def test_same_as_other_type_is_new_item() -> None:
    # Алекс согласился на открытую просьбу: новый promise_mine, просьба — в done_items
    open_items = [OpenItem(11, "request_to_me", "Посмотреть договор", 555, None)]
    a = analysis(
        items=[item("promise_mine", "Посмотреть договор завтра", same_as=11)],
        done_items=[11],
    )
    plan = plan_items(a, ctx([msg(1)], open_items=open_items), LABELS, extract=True)
    assert plan.seen_ids == []
    assert [(n.type, n.text) for n in plan.new] == [("promise_mine", "Посмотреть договор завтра")]
    assert plan.done_hint_ids == [11]


def test_done_items_only_open_in_chat() -> None:
    open_items = [OpenItem(12, "promise_mine", "x", 555, None)]
    a = analysis(done_items=[12, 13, 12])
    plan = plan_items(a, ctx([msg(1)], open_items=open_items), LABELS, extract=True)
    assert plan.done_hint_ids == [12]


def test_private_person_defaults_to_counterpart() -> None:
    a = analysis(
        items=[
            item("promise_mine", "Пришлю договор", person=None),
            item("request_to_me", "Посмотреть смету", person="p1"),
            item("decision", "Встречаемся в пятницу", person=None),
        ]
    )
    plan = plan_items(a, ctx([msg(1)]), LABELS, extract=True)
    persons = {n.type: n.person_id for n in plan.new}
    assert persons == {"promise_mine": 555, "request_to_me": 555, "decision": None}
    group = ctx([msg(1)], chat_kind="group", chat_id=-100500)
    plan_g = plan_items(a, group, {"p1": None, "p2": 300}, extract=True)
    assert all(n.person_id is None for n in plan_g.new)


def test_unknown_source_becomes_none() -> None:
    a = analysis(items=[item(source=1), item("deadline", "Сдать отчёт", source=999)])
    plan = plan_items(a, ctx([msg(1, out=True)]), LABELS, extract=True)
    assert [n.source_message_id for n in plan.new] == [1, None]


def test_plan_items_due_and_dedup_key() -> None:
    a = analysis(
        items=[
            item(text="Пришлю договор!", due="2026-11-20", due_text="до пятницы"),
            item("deadline", "Сдать отчёт", due="в пятницу", due_text="в пятницу"),
            item(text="пришлю договор"),  # повтор внутри ответа
            item(text="   "),  # пустой — пропускаем
        ]
    )
    plan = plan_items(a, ctx([msg(1)]), LABELS, extract=True)
    assert len(plan.new) == 2
    first, second = plan.new
    assert first.due_date == date(2026, 11, 20) and first.due_text == "до пятницы"
    assert first.dedup_key == "пришлю договор|555"
    assert second.due_date is None and second.due_text == "в пятницу"


def test_schema_is_lenient_to_ranges_and_lengths() -> None:
    a = analysis(
        summary="с" * 2000,
        topics=[f"t{i}" for i in range(9)],
        importance=7,
        importance_reason="п" * 900,
        items=[item(text="т" * 900)],
    )
    assert len(a.summary) == 1000
    assert len(a.topics) == 5
    assert a.importance == 3
    assert len(a.importance_reason) == 300
    assert len(a.items[0].text) == 500
    assert analysis(importance=-2).importance == 0


def test_schema_caps_entities_topics_due_text() -> None:
    a = analysis(
        topics=["т" * 150],
        entities=[{"kind": "other", "value": str(i)} for i in range(15)],
        items=[item(due_text="д" * 300)],
    )
    assert len(a.entities) == 10
    assert a.topics == ["т" * 100]
    assert a.items[0].due_text == "д" * 200
    assert analysis(items=[item(due_text=None)]).items[0].due_text is None


def test_schema_rejects_unknown_type_and_extra_fields() -> None:
    with pytest.raises(ValidationError):
        analysis(items=[item("bogus")])
    with pytest.raises(ValidationError):
        analysis(extra="x")
    with pytest.raises(ValidationError):
        bad = item()
        del bad["same_as"]
        analysis(items=[bad])


def _walk(node: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if isinstance(node, dict):
        out.append(node)
        for v in node.values():
            out.extend(_walk(v))
    elif isinstance(node, list):
        for v in node:
            out.extend(_walk(v))
    return out


def test_strict_schema_has_no_refs_and_forbids_extra() -> None:
    schema = strict_schema(EpisodeAnalysis)
    dumped = json.dumps(schema)
    for word in ("$ref", "$defs", '"title"', '"default"', '"format"', "anyOf"):
        assert word not in dumped
    objects = [n for n in _walk(schema) if n.get("type") == "object"]
    assert len(objects) == 3  # анализ, сущность, пункт
    for o in objects:
        assert o["additionalProperties"] is False
        assert sorted(o["required"]) == sorted(o["properties"])
    item_props = schema["properties"]["items"]["items"]["properties"]
    assert item_props["person"]["type"] == ["string", "null"]
    assert item_props["same_as"]["type"] == ["integer", "null"]
    assert "bogus" not in item_props["type"]["enum"]
    assert len(item_props["type"]["enum"]) == 6


def test_discussion_and_another_speakers_words_are_not_my_promise() -> None:
    c = ctx(
        [
            msg(1, text="Можешь прислать смету?"),
            msg(2, text="Можно было бы обсудить смету", out=True),
        ]
    )
    a = analysis(
        items=[
            item(source=1),
            item(text="Обсудить смету", source=2),
            item("decision", text="Обсудить смету", source=2),
            item("request_to_me", text="Прислать смету", source=1),
        ]
    )
    assert [i.type for i in plan_items(a, c, LABELS, True).new] == ["request_to_me"]


@pytest.mark.parametrize(
    "reply",
    [
        "Пришлю договор",
        "Не отправил договор",
        "Отправил договор?",
        "Отправил договор, но пока без подписи",
        "Отправил счёт",
        "Ок",
        "Отправил только проект договора",
        "Отправил договор другому клиенту",
    ],
)
def test_insufficient_evidence(reply: str) -> None:
    from diane.processing.rules import confirms_delivery

    assert not confirms_delivery("Прислать договор", "Пришлёшь договор?", reply)


def test_explicit_answer_requires_a_single_time_question() -> None:
    from diane.processing.rules import confirms_time_answer

    assert confirms_time_answer("Во сколько встреча?", "В 15:30.")
    assert not confirms_time_answer("Во сколько встреча и где?", "В 15:30.")
    assert not confirms_time_answer("Во сколько встреча?", "В 15:30?")
    assert not confirms_time_answer("Во сколько встреча?", "В 25:30")
    assert not confirms_time_answer("Во сколько встреча?", "Наверное, в 15:30")


def test_short_direct_answer_with_open_question_is_analyzed() -> None:
    c = ctx(
        [msg(2, text="В 17:00", out=True, reply_to=1)],
        open_items=[OpenItem(12, "question_to_me", "Во сколько созвон?", 555, None)],
    )
    assert skip_reason(c, 15) is None
    assert skip_reason(replace(c, open_items=[]), 15) == "trivial"


def test_short_incoming_reminder_needs_analysis() -> None:
    items = [OpenItem(12, "request_to_me", "Отправить смету", 555, None)]
    assert skip_reason(ctx([msg(1, text="Напоминаю")], open_items=items), 15) is None
    assert skip_reason(ctx([msg(1, text="ок")], open_items=items), 15) == "trivial"


def test_my_own_request_is_not_my_debt() -> None:
    c = ctx([msg(1, text="Можешь собрать данные?", out=True)])
    for kind in ("request_to_me", "question_to_me"):
        a = analysis(items=[item(kind, source=1)])
        assert not plan_items(a, c, LABELS, True).new
