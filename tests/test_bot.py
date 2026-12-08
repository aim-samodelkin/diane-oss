import json
import logging
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from aiogram.methods import (
    AnswerCallbackQuery,
    EditMessageReplyMarkup,
    EditMessageText,
    SendMessage,
    SetChatMenuButton,
    SetMyCommands,
)
from aiogram.types import InlineKeyboardMarkup
from botfakes import (
    NOW,
    OWNER,
    STRANGER,
    FakeItems,
    callback_update,
    make_bot,
    message_update,
)
from fakes import FakeLLM, FakeReports, FakeSpendRepo, make_item, make_settings

from diane.bot.__main__ import make_dispatcher, setup_bot
from diane.bot.callbacks import ChatCb, ItemCb, ListCb, item_button
from diane.bot.handlers import BotDeps, markup
from diane.items import ItemAction
from diane.llm.budget import Budget, BudgetedLLM
from diane.reports.build import ReportDeps
from diane.reports.template import load_template
from diane.views import Button, EpisodeBrief, ItemView

MSK = ZoneInfo("Europe/Moscow")


def _deps(
    items: FakeItems,
    reports: FakeReports | None = None,
    llm: FakeLLM | None = None,
    webapp_url: str | None = None,
) -> BotDeps:
    reports = reports or FakeReports()
    spend = FakeSpendRepo(lambda: NOW)
    budget = Budget(spend, Decimal("0.3"), Decimal("10"), Decimal("0.05"), MSK, lambda: NOW)
    report_deps = ReportDeps(
        reports,
        BudgetedLLM(llm or FakeLLM([]), budget, spend),
        make_settings(),
        load_template(Path("prompts/daily_report.yaml")),
    )
    return BotDeps(  # type: ignore[arg-type]
        items, reports, report_deps, MSK, lambda: NOW, webapp_url=webapp_url
    )


async def _feed(deps: BotDeps, *updates: object) -> list[object]:
    bot, session = make_bot()
    dp = make_dispatcher(deps, OWNER)
    for u in updates:
        await dp.feed_update(bot, u)  # type: ignore[arg-type]
    return session.calls


async def test_stranger_message_and_callback_get_no_reply() -> None:
    items = FakeItems([make_item(5)])
    calls = await _feed(
        _deps(items),
        message_update("/start", uid=STRANGER),
        message_update("/promises", uid=STRANGER),
        callback_update(ItemCb(a="done", id=5).pack(), uid=STRANGER),
    )
    assert calls == []
    assert items.applied == [] and items.pages == []


async def test_group_message_from_owner_ignored() -> None:
    calls = await _feed(_deps(FakeItems()), message_update("/start", chat_type="group"))
    assert calls == []


async def test_start_lists_commands() -> None:
    calls = await _feed(_deps(FakeItems()), message_update("/start"))
    assert len(calls) == 1 and isinstance(calls[0], SendMessage)
    assert "/today" in calls[0].text and calls[0].chat_id == OWNER


async def test_other_text_gets_help() -> None:
    calls = await _feed(_deps(FakeItems()), message_update("привет"), message_update("/nope"))
    for c in calls:
        assert "текстом" in c.text and "/who" in c.text  # type: ignore[attr-defined]


def _report_markup(*ids: int, card: int = 0) -> InlineKeyboardMarkup:
    return markup([[item_button(n, i, card) for n, i in enumerate(ids, start=1)]])  # type: ignore[return-value]


async def test_first_number_sends_card_and_links_list() -> None:
    items = FakeItems([make_item(5), make_item(6)])
    update = callback_update(ItemCb(a="show", id=5).pack(), markup=_report_markup(5, 6))
    calls = await _feed(_deps(items), update)
    sends = [c for c in calls if isinstance(c, SendMessage)]
    assert len(sends) == 1 and "пункт 5" in sends[0].text
    relink = [c for c in calls if isinstance(c, EditMessageReplyMarkup)]
    assert len(relink) == 1 and relink[0].message_id == 7
    card_id = next(i for i, c in enumerate(calls, start=101) if c is sends[0])
    buttons = [b for row in relink[0].reply_markup.inline_keyboard for b in row]  # type: ignore[union-attr]
    assert [ItemCb.unpack(b.callback_data).d for b in buttons] == [card_id, card_id]  # type: ignore[arg-type]
    assert any(isinstance(c, AnswerCallbackQuery) for c in calls)


async def test_next_number_edits_card_in_place() -> None:
    items = FakeItems([make_item(5), make_item(6)])
    update = callback_update(
        ItemCb(a="show", id=6, d=42).pack(), markup=_report_markup(5, 6, card=42)
    )
    calls = await _feed(_deps(items), update)
    assert not [c for c in calls if isinstance(c, SendMessage)]
    edits = [c for c in calls if isinstance(c, EditMessageText)]
    assert len(edits) == 1 and edits[0].message_id == 42 and "пункт 6" in edits[0].text
    assert not [c for c in calls if isinstance(c, EditMessageReplyMarkup)]


async def test_deleted_card_sends_new_one() -> None:
    items = FakeItems([make_item(5)])
    bot, session = make_bot()
    session.deleted.add(42)
    dp = make_dispatcher(_deps(items), OWNER)
    update = callback_update(ItemCb(a="show", id=5, d=42).pack(), markup=_report_markup(5, card=42))
    await dp.feed_update(bot, update)
    assert len(session.of(SendMessage)) == 1
    assert len(session.of(EditMessageReplyMarkup)) == 1


async def test_list_paging_keeps_card() -> None:
    items = FakeItems([make_item(i) for i in range(12)])
    calls = await _feed(_deps(items), callback_update(ListCb(tab="mine", page=1, c=42).pack()))
    edit = next(c for c in calls if isinstance(c, EditMessageText))
    buttons = [b for row in edit.reply_markup.inline_keyboard for b in row]  # type: ignore[union-attr]
    datas = [b.callback_data for b in buttons]
    shows = [ItemCb.unpack(d) for d in datas if d.startswith("i:")]  # type: ignore[union-attr]
    lists = [ListCb.unpack(d) for d in datas if d.startswith("l:")]  # type: ignore[union-attr]
    assert shows and all(x.d == 42 for x in shows)
    assert lists and all(x.c == 42 for x in lists)


async def test_done_edits_card_and_calls_apply() -> None:
    items = FakeItems([make_item(5)])
    calls = await _feed(_deps(items), callback_update(ItemCb(a="done", id=5).pack()))
    assert items.applied == [(5, ItemAction.DONE, None)]
    edits = [c for c in calls if isinstance(c, EditMessageText)]
    assert len(edits) == 1 and "✓ Сделано" in edits[0].text
    kb = edits[0].reply_markup.inline_keyboard  # type: ignore[union-attr]
    assert [b.text for row in kb for b in row] == ["Вернуть"]


async def test_snooze_menu_then_three_days() -> None:
    items = FakeItems([make_item(5)])
    calls = await _feed(
        _deps(items),
        callback_update(ItemCb(a="snz", id=5).pack()),
        callback_update(ItemCb(a="snooze", id=5, d=3).pack()),
    )
    edits = [c for c in calls if isinstance(c, EditMessageText)]
    assert "на сколько" in edits[0].text
    assert items.applied == [(5, ItemAction.SNOOZE, 3)]


async def test_undo_conflict_answers_callback() -> None:
    items = FakeItems([make_item(5, status="done")])
    items.conflict_on_undo = True
    calls = await _feed(_deps(items), callback_update(ItemCb(a="undo", id=5).pack()))
    answers = [c for c in calls if isinstance(c, AnswerCallbackQuery)]
    assert answers[0].text == "Уже есть такой открытый пункт" and answers[0].show_alert


async def test_missing_item() -> None:
    calls = await _feed(_deps(FakeItems()), callback_update(ItemCb(a="done", id=9).pack()))
    answers = [c for c in calls if isinstance(c, AnswerCallbackQuery)]
    assert answers[0].text == "Пункт не найден"


async def test_today_edits_placeholder() -> None:
    last = NOW - timedelta(hours=15)
    reports = FakeReports(
        episodes=[EpisodeBrief(7, "Петя", 3, "поставка", "срок")],
        new_items=[make_item(1)],
        last=last,
    )
    llm = FakeLLM([json.dumps({"items": [{"episode_id": 7, "text": "Петя — поставка"}]})])
    calls = await _feed(_deps(FakeItems(), reports, llm), message_update("/today"))
    assert isinstance(calls[0], SendMessage) and calls[0].text == "Собираю…"
    edit = calls[1]
    assert isinstance(edit, EditMessageText)
    assert "Петя — поставка" in edit.text and "пункт 1" in edit.text
    assert reports.saved[0]["kind"] == "today"
    assert (reports.saved[0]["start"], reports.saved[0]["end"]) == (last, NOW)
    assert await reports.last_end("daily") == last  # окно итогов не сдвинулось


async def test_promises_and_paging() -> None:
    items = FakeItems([make_item(i) for i in range(12)])
    calls = await _feed(
        _deps(items),
        message_update("/promises"),
        callback_update(ListCb(tab="mine", page=1).pack()),
    )
    assert "Я обещал" in calls[0].text  # type: ignore[attr-defined]
    assert items.pages == [(["promise_mine"], 0, 10), (["promise_mine"], 10, 10)]
    edit = next(c for c in calls if isinstance(c, EditMessageText))
    assert "11. пункт 10" in edit.text


async def test_chats_mode_change() -> None:
    items = FakeItems()
    calls = await _feed(
        _deps(items),
        message_update("/chats"),
        callback_update(ChatCb(a="show", id=-5).pack()),
        callback_update(ChatCb(a="off", id=-5).pack()),
    )
    assert "Работа" in calls[0].text  # type: ignore[attr-defined]
    assert items.modes == [(-5, "off")]
    edits = [c for c in calls if isinstance(c, EditMessageText)]
    assert "Режим: выключен" in edits[-1].text


async def test_handler_error_logs_type_only(caplog: pytest.LogCaptureFixture) -> None:
    class Broken(FakeItems):
        async def page(self, *a: object, **kw: object) -> tuple[list[object], int]:
            raise RuntimeError("текст пункта про Петю")

    caplog.set_level(logging.DEBUG)
    await _feed(_deps(Broken()), message_update("/promises"))  # не бросает
    assert "ошибка в хендлере: RuntimeError" in caplog.text
    assert "Петю" not in caplog.text


async def test_run_needs_owner_and_token(caplog: pytest.LogCaptureFixture) -> None:
    from pydantic import SecretStr

    from diane.bot.__main__ import run

    slept: list[float] = []

    async def sleep(t: float) -> None:
        slept.append(t)

    def no_bot(token: str) -> object:
        raise AssertionError("бот не должен создаваться")

    assert await run(make_settings(), bot_factory=no_bot, sleep=sleep) == 1  # type: ignore[arg-type]
    s = make_settings(telegram_bot_token=SecretStr("42:T"))
    assert await run(s, bot_factory=no_bot, sleep=sleep) == 1  # type: ignore[arg-type]
    assert "OWNER_TELEGRAM_ID" in caplog.text and slept == [60.0, 60.0]


async def test_status_shows_screen() -> None:
    from diane.bot.screens import Screen

    deps = _deps(FakeItems())
    asked: list[object] = []

    async def status(now: object) -> Screen:
        asked.append(now)
        return Screen("<b>Статус</b>\nПроблем нет", [])

    deps.status = status
    calls = await _feed(deps, message_update("/status"))
    assert asked == [NOW]
    assert "Проблем нет" in calls[0].text  # type: ignore[attr-defined]


async def test_watch_loop_beats_and_alerts() -> None:
    import asyncio

    from fakes import FakeOps

    from diane.bot.__main__ import watch_loop

    ops = FakeOps({"worker": NOW - timedelta(minutes=30)})
    sent: list[str] = []

    class N:
        async def send_rich(self, text: str, keyboard: object = None) -> int | None:
            sent.append(text)
            return 1

    async def sleep(_: float) -> None:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await watch_loop(ops, N(), make_settings(), clock=lambda: NOW, sleep=sleep)  # type: ignore[arg-type]
    assert ops.beats["bot"] == NOW
    assert sent and sent[0].startswith("⚠️ worker не на связи")


async def test_today_failure_edits_placeholder(caplog: pytest.LogCaptureFixture) -> None:
    class Broken(FakeReports):
        async def episodes(self, *a: object, **kw: object) -> list[EpisodeBrief]:
            raise RuntimeError("текст эпизода")

    calls = await _feed(_deps(FakeItems(), Broken()), message_update("/today"))
    edit = next(c for c in calls if isinstance(c, EditMessageText))
    assert "Не получилось" in edit.text
    assert "/today не собран: RuntimeError" in caplog.text and "текст эпизода" not in caplog.text


async def test_forged_snooze_days_ignored() -> None:
    items = FakeItems([make_item(5)])
    calls = await _feed(_deps(items), callback_update(ItemCb(a="snooze", id=5, d=5).pack()))
    assert items.applied == []
    assert any(isinstance(c, AnswerCallbackQuery) for c in calls)


async def test_callback_answered_before_edit() -> None:
    items = FakeItems([make_item(5)])
    calls = await _feed(_deps(items), callback_update(ItemCb(a="done", id=5).pack()))
    kinds = [type(c).__name__ for c in calls]
    assert kinds.index("AnswerCallbackQuery") < kinds.index("EditMessageText")


# --- /people ---

from botfakes import FakePeopleView  # noqa: E402
from test_screens import pview  # noqa: E402

from diane.bot.callbacks import PersonCb  # noqa: E402


def _pdeps(people: FakePeopleView) -> BotDeps:
    deps = _deps(FakeItems())
    deps.people = people  # type: ignore[assignment]
    return deps


async def test_people_command_lists_important() -> None:
    people = FakePeopleView([pview(500), pview(501, important=False)])
    calls = await _feed(_pdeps(people), message_update("/people"))
    text = calls[0].text  # type: ignore[attr-defined]
    assert "Петя 500" in text and "Петя 501" not in text
    assert people.queries == [None]


async def test_people_search_by_name() -> None:
    people = FakePeopleView([pview(500, name="Вася"), pview(501, name="Петя")])
    calls = await _feed(_pdeps(people), message_update("/people вас"))
    assert "Вася" in calls[0].text and "Петя" not in calls[0].text  # type: ignore[attr-defined]
    assert people.queries == ["вас"]


async def test_person_label_button_sets_and_shows() -> None:
    people = FakePeopleView([pview(500)])
    calls = await _feed(
        _pdeps(people),
        callback_update(PersonCb(a="show", id=500).pack()),
        callback_update(PersonCb(a="ignore", id=500).pack()),
        callback_update(PersonCb(a="clear", id=500).pack()),
        callback_update(PersonCb(a="list", id=0).pack()),
    )
    assert people.labels == [(500, "ignore"), (500, None)]
    edits = [c for c in calls if isinstance(c, EditMessageText)]
    assert "Петя 500" in edits[0].text
    assert "Метка: игнорировать" in edits[1].text
    assert "Важные люди" in edits[-1].text


async def test_stranger_people_command_no_reply() -> None:
    people = FakePeopleView([pview(500)])
    calls = await _feed(
        _pdeps(people),
        message_update("/people", uid=STRANGER),
        callback_update(PersonCb(a="important", id=500).pack(), uid=STRANGER),
    )
    assert calls == [] and people.labels == [] and people.queries == []


# --- вопросы Дайане и /who ---

from botfakes import forward_update  # noqa: E402
from fakes import FakeToolBox, make_hit  # noqa: E402

from diane.agent.types import ItemRef, PersonBrief, PersonRef  # noqa: E402
from diane.llm.types import LLMError  # noqa: E402

_FIELDS = ("query", "name", "kind", "person_id", "chat_id", "episode_id", "since", "until")


def _step(calls: list[dict[str, object]] | None = None, answer: str | None = None) -> str:
    sources = ["S1"] if answer and "[S1]" in answer else []
    return json.dumps({"calls": calls or [], "answer": answer, "sources": sources})


def _qdeps(tools: FakeToolBox, llm: FakeLLM | None) -> BotDeps:
    deps = _deps(FakeItems(), llm=llm)
    deps.tools = tools
    deps.llm = deps.report_deps.llm if llm is not None else None
    deps.settings = make_settings()
    return deps


async def test_question_answer_edits_placeholder() -> None:
    tools = FakeToolBox(hits=[make_hit(11, text="плитка <в четверг>")])
    search = {"tool": "search", **{f: None for f in _FIELDS}, "query": "плитка"}
    llm = FakeLLM([_step([search]), _step(answer="Решили везти в четверг [S1].")])
    calls = await _feed(_qdeps(tools, llm), message_update("что решили с плиткой?"))
    assert isinstance(calls[0], SendMessage) and calls[0].text == "Ищу…"
    edit = calls[1]
    assert isinstance(edit, EditMessageText) and edit.message_id == 101
    assert "Решили везти в четверг [1]." in edit.text and "<b>Источники</b>" in edit.text
    assert 'href="https://t.me/c/123/45"' in edit.text
    assert tools.calls[0][0] == "search"


async def test_question_without_model_shows_hits() -> None:
    tools = FakeToolBox(hits=[make_hit(11, text="плитка в четверг")])
    calls = await _feed(_qdeps(tools, FakeLLM([LLMError("no_key")])), message_update("плитка"))
    edit = calls[1]
    assert isinstance(edit, EditMessageText)
    assert edit.text.startswith("Модель сейчас недоступна. Вот что нашла:")
    assert "плитка в четверг" in edit.text
    assert tools.calls == [("search", ("плитка", None, None, None, None))]

    calls = await _feed(_qdeps(FakeToolBox(), None), message_update("плитка"))
    assert calls[1].text == "Модель сейчас недоступна. Ничего не нашла."  # type: ignore[attr-defined]

    deps = _qdeps(FakeToolBox(hits=[make_hit()]), FakeLLM([]))
    spend = deps.report_deps.llm._repo  # type: ignore[attr-defined]
    spend.add_spent(NOW, "1")
    calls = await _feed(deps, message_update("плитка"))
    assert calls[1].text.startswith("Дневной лимит на модель исчерпан. Вот что нашла:")  # type: ignore[attr-defined]


async def test_question_failure_edits_placeholder(caplog: pytest.LogCaptureFixture) -> None:
    class Broken(FakeToolBox):
        async def search(self, *a: object, **kw: object) -> object:  # type: ignore[override]
            raise RuntimeError("текст переписки")

    caplog.set_level(logging.DEBUG)
    calls = await _feed(_qdeps(Broken(), None), message_update("секретный вопрос"))
    assert calls[1].text == "Не получилось ответить. Попробуй позже."  # type: ignore[attr-defined]
    assert "RuntimeError" in caplog.text
    assert "секретный" not in caplog.text and "переписки" not in caplog.text


async def test_forwarded_text_is_not_question() -> None:
    tools = FakeToolBox()
    calls = await _feed(_qdeps(tools, FakeLLM([])), forward_update("переслано"))
    assert tools.calls == [] and "Ищу" not in calls[0].text  # type: ignore[attr-defined]


async def test_stranger_question_gets_no_reply() -> None:
    tools = FakeToolBox()
    calls = await _feed(_qdeps(tools, FakeLLM([])), message_update("кто такой Петя", STRANGER))
    assert calls == [] and tools.calls == []


def _ref(pid: int, name: str) -> PersonRef:
    return PersonRef(pid, name, None, False, None)


def _brief(pid: int, name: str) -> PersonBrief:
    item = ItemRef(1, "promise_mine", "прислать договор", "open", name, None, NOW)
    return PersonBrief(_ref(pid, name), "Кто: поставщик", None, [item], [make_hit(3)])


async def test_who_one_many_none() -> None:
    calls = await _feed(_qdeps(FakeToolBox(), None), message_update("/who"))
    assert calls[0].text == "Напиши имя: /who Петя"  # type: ignore[attr-defined]

    tools = FakeToolBox()
    calls = await _feed(_qdeps(tools, None), message_update("/who Вася"))
    assert "Не нашла" in calls[0].text and tools.calls == [("find_people", ("Вася",))]  # type: ignore[attr-defined]

    tools = FakeToolBox(people=[_ref(501, "Вася")], briefs={501: _brief(501, "Вася")})
    calls = await _feed(_qdeps(tools, None), message_update("/who Вася"))
    text = calls[0].text  # type: ignore[attr-defined]
    assert "<b>Вася</b>" in text and "прислать договор" in text and "Кто: поставщик" in text

    tools = FakeToolBox(people=[_ref(501, "Вася"), _ref(502, "Василий")])
    calls = await _feed(_qdeps(tools, None), message_update("/who Вас"))
    send = calls[0]
    assert isinstance(send, SendMessage)
    kb = send.reply_markup.inline_keyboard  # type: ignore[union-attr]
    datas = [b.callback_data for row in kb for b in row]
    assert datas == [PersonCb(a="brief", id=501).pack(), PersonCb(a="brief", id=502).pack()]
    assert "Василий" in send.text


async def test_brief_button_edits_message() -> None:
    tools = FakeToolBox(briefs={501: _brief(501, "Вася")})
    calls = await _feed(
        _qdeps(tools, None),
        callback_update(PersonCb(a="brief", id=501, page=1).pack()),
        callback_update(PersonCb(a="brief", id=999).pack()),
    )
    edits = [c for c in calls if isinstance(c, EditMessageText)]
    assert len(edits) == 1 and "<b>Вася</b>" in edits[0].text
    answers = [c for c in calls if isinstance(c, AnswerCallbackQuery)]
    assert answers[-1].text == "Человек не найден"


WEBAPP = "https://d.example/app/"


async def test_setup_bot_sets_menu_button_for_owner() -> None:
    bot, session = make_bot()
    await setup_bot(bot, OWNER, WEBAPP)
    (call,) = session.of(SetChatMenuButton)
    assert call.chat_id == OWNER
    assert call.menu_button.text == "Дайана"  # type: ignore[union-attr]
    assert call.menu_button.web_app.url == WEBAPP  # type: ignore[union-attr]
    assert len(session.of(SetMyCommands)) == 1


async def test_card_has_context_web_app_button() -> None:
    items = FakeItems([make_item(5)])
    update = callback_update(ItemCb(a="show", id=5).pack(), markup=_report_markup(5))
    calls = await _feed(_deps(items, webapp_url=WEBAPP), update)
    (send,) = [c for c in calls if isinstance(c, SendMessage)]
    last = send.reply_markup.inline_keyboard[-1]  # type: ignore[union-attr]
    assert last[0].text == "Контекст" and last[0].web_app.url == f"{WEBAPP}?item=5"  # type: ignore[union-attr]
    assert last[0].callback_data is None


async def test_relink_keeps_web_app_button() -> None:
    items = FakeItems([make_item(5)])
    listing = InlineKeyboardMarkup(
        inline_keyboard=[
            *_report_markup(5).inline_keyboard,
            *markup([[Button("Открыть Дайану", web_app=WEBAPP)]]).inline_keyboard,  # type: ignore[union-attr]
        ]
    )
    calls = await _feed(
        _deps(items), callback_update(ItemCb(a="show", id=5).pack(), markup=listing)
    )
    (relink,) = [c for c in calls if isinstance(c, EditMessageReplyMarkup)]
    last = relink.reply_markup.inline_keyboard[-1][0]  # type: ignore[union-attr]
    assert last.web_app.url == WEBAPP and last.callback_data is None  # type: ignore[union-attr]


async def test_setup_bot_without_webapp_resets_menu_button() -> None:
    bot, session = make_bot()
    await setup_bot(bot, OWNER, None)
    (call,) = session.of(SetChatMenuButton)
    assert call.chat_id == OWNER and call.menu_button.type == "default"  # type: ignore[union-attr]


# --- черновик ответа ---
from fakes import FakeDrafts  # noqa: E402

from diane.agent.types import DraftContext, EpisodeLine, ItemTarget  # noqa: E402
from diane.llm.types import LLMError as DraftLLMError  # noqa: E402

_REPLY = json.dumps({"draft": "пришлю в четверг <ок>", "note": "проверь дату"}, ensure_ascii=False)
_TARGET = ItemTarget(5, "request_to_me", "прислать накладную", "open", -1, 11, NOW)
_CTX = DraftContext(
    "Петя",
    "private",
    "Петя",
    [EpisodeLine(1, NOW, "Петя", "пришлёшь накладную?", None)],
    None,
    ["ок", "щас гляну"],
)


def _ddeps(
    llm: FakeLLM,
    item: ItemView | None = None,
    drafts: FakeDrafts | None = None,
) -> tuple[BotDeps, FakeDrafts]:
    drafts = drafts or FakeDrafts(_TARGET, _CTX)
    deps = _deps(FakeItems([item or make_item(5, "request_to_me")]), llm=llm)
    deps.tools = FakeToolBox()
    deps.llm = deps.report_deps.llm
    deps.settings = make_settings()
    deps.drafts = drafts  # type: ignore[assignment]
    return deps, drafts


async def test_draft_button_makes_draft_in_new_message() -> None:
    deps, _ = _ddeps(FakeLLM([_REPLY]))
    calls = await _feed(deps, callback_update(ItemCb(a="draft", id=5).pack()))
    assert isinstance(calls[0], AnswerCallbackQuery)
    send = calls[1]
    assert isinstance(send, SendMessage) and send.text == "Готовлю черновик…"
    edit = calls[2]
    assert isinstance(edit, EditMessageText) and edit.message_id == 102
    assert edit.text.startswith("<b>Черновик ответа · Петя</b>")
    assert "Не отправлен: скопируй и отправь сам." in edit.text
    assert "<pre>пришлю в четверг &lt;ок&gt;</pre>" in edit.text and "проверь дату" in edit.text
    assert isinstance(edit.reply_markup, InlineKeyboardMarkup)
    data = [b.callback_data for row in edit.reply_markup.inline_keyboard for b in row]
    assert data == [ItemCb(a="draft", id=5).pack(), ItemCb(a="bad", id=5).pack()]
    assert len(calls) == 3


async def test_draft_sent_only_to_owner() -> None:
    deps, _ = _ddeps(FakeLLM([_REPLY, _REPLY]))
    calls = await _feed(deps, callback_update(ItemCb(a="draft", id=5).pack()))
    out = [c for c in calls if isinstance(c, SendMessage | EditMessageText)]
    assert out and all(c.chat_id == OWNER for c in out)
    # чужому — ни ответа, ни запроса к модели
    deps, drafts = _ddeps(FakeLLM([]))
    calls = await _feed(deps, callback_update(ItemCb(a="draft", id=5).pack(), STRANGER))
    assert calls == [] and drafts.asked == []
    # и ничего не уходит как «отправка от имени Алекса»
    from aiogram.methods import ForwardMessage, SendDocument, SendPhoto  # noqa: PLC0415

    assert not any(isinstance(c, ForwardMessage | SendPhoto | SendDocument) for c in calls)


async def test_draft_unavailable_edits_placeholder() -> None:
    cases = [
        (FakeLLM([DraftLLMError("no_key")]), "Модель сейчас недоступна"),
        (FakeLLM(["x", "y"]), "Не получилось разобрать ответ модели"),
    ]
    for llm, reason in cases:
        deps, _ = _ddeps(llm)
        calls = await _feed(deps, callback_update(ItemCb(a="draft", id=5).pack()))
        assert calls[2].text == f"Не получилось подготовить черновик: {reason}"  # type: ignore[attr-defined]
    deps, _ = _ddeps(FakeLLM([_REPLY]))
    deps.report_deps.llm._repo.add_spent(NOW, "1")  # type: ignore[attr-defined]
    calls = await _feed(deps, callback_update(ItemCb(a="draft", id=5).pack()))
    assert calls[2].text == "Не получилось подготовить черновик: Дневной лимит на модель исчерпан"  # type: ignore[attr-defined]


async def test_draft_wrong_item_and_failure(caplog: pytest.LogCaptureFixture) -> None:
    # пункт другого типа или закрытый — черновика нет, модель не зовём
    for item in (make_item(5, "promise_mine"), make_item(5, "request_to_me", "done")):
        llm = FakeLLM([])
        deps, _ = _ddeps(llm, item)
        calls = await _feed(deps, callback_update(ItemCb(a="draft", id=5).pack()))
        assert len(calls) == 1 and isinstance(calls[0], AnswerCallbackQuery) and llm.calls == 0

    # контекст не собрался — сообщение об ошибке, без текстов в логе
    class Broken(FakeDrafts):
        async def draft_context(self, *a: object) -> object:  # type: ignore[override]
            raise RuntimeError("текст переписки")

    caplog.set_level(logging.DEBUG)
    deps, _ = _ddeps(FakeLLM([]), drafts=Broken(_TARGET, _CTX))
    calls = await _feed(deps, callback_update(ItemCb(a="draft", id=5).pack()))
    assert calls[2].text == "Не получилось подготовить черновик. Попробуй позже."  # type: ignore[attr-defined]
    assert "RuntimeError" in caplog.text and "переписки" not in caplog.text


async def test_draft_without_wiring_says_so() -> None:
    deps = _deps(FakeItems([make_item(5, "request_to_me")]))
    calls = await _feed(deps, callback_update(ItemCb(a="draft", id=5).pack()))
    assert len(calls) == 1 and isinstance(calls[0], AnswerCallbackQuery)
    assert calls[0].text == "Черновики появятся вместе с поиском."


async def test_bad_draft_writes_feedback() -> None:
    deps, drafts = _ddeps(FakeLLM([]))
    calls = await _feed(deps, callback_update(ItemCb(a="bad", id=5).pack()))
    assert drafts.bad == [5]
    assert isinstance(calls[0], AnswerCallbackQuery) and calls[0].text == "Учту"
    assert len(calls) == 1  # сообщение с черновиком не трогаем
    deps, drafts = _ddeps(FakeLLM([]))
    calls = await _feed(deps, callback_update(ItemCb(a="bad", id=99).pack()))
    assert drafts.bad == [] and calls[0].text == "Пункт не найден"  # type: ignore[attr-defined]
    calls = await _feed(deps, callback_update(ItemCb(a="bad", id=5).pack(), STRANGER))
    assert calls == [] and drafts.bad == []


async def test_draft_double_press_prepares_once() -> None:
    import asyncio  # noqa: PLC0415

    gate = asyncio.Event()

    class Slow(FakeLLM):
        async def complete(self, req):  # type: ignore[no-untyped-def,override]
            await gate.wait()
            return await super().complete(req)

    llm = Slow([_REPLY, _REPLY])
    deps, _ = _ddeps(llm)
    bot, session = make_bot()
    dp = make_dispatcher(deps, OWNER)
    upd = callback_update(ItemCb(a="draft", id=5).pack())
    first = asyncio.create_task(dp.feed_update(bot, upd))  # type: ignore[arg-type]
    await asyncio.sleep(0.05)
    await dp.feed_update(bot, upd)  # type: ignore[arg-type]
    answers = [c.text for c in session.calls if isinstance(c, AnswerCallbackQuery)]
    assert answers[-1] == "Уже готовлю" and llm.calls == 0
    gate.set()
    await first
    assert llm.calls == 1
    # после готовности можно просить ещё вариант
    await dp.feed_update(bot, upd)  # type: ignore[arg-type]
    assert llm.calls == 2


# --- пересланное сообщение: меню, пункт, напоминание, черновик, контекст ---

from datetime import UTC, date, datetime  # noqa: E402

from aiogram.types import (  # noqa: E402
    Chat,
    MessageOriginChannel,
    MessageOriginChat,
    MessageOriginUser,
    User,
)
from botfakes import forwarded  # noqa: E402
from fakes import FakeForwards, FakeReminders  # noqa: E402

from diane.agent.types import ForwardMatch  # noqa: E402
from diane.bot.callbacks import FwdCb  # noqa: E402

AT = NOW - timedelta(hours=1)  # 14.11 14:00 по Москве
PETYA = MessageOriginUser(date=AT, sender_user=User(id=500, is_bot=False, first_name="Петя"))
MATCH = ForwardMatch(500, 7, 11, "Петя Иванов", "private", False, AT)
_ITEM = json.dumps(
    {"type": "request_to_me", "text": "Прислать Пете накладную", "due": "2026-11-16",
     "due_text": "в понедельник"},
    ensure_ascii=False,
)  # fmt: skip


def _fdeps(
    forwards: FakeForwards, llm: FakeLLM | None = None, tools: FakeToolBox | None = None
) -> BotDeps:
    deps = _deps(FakeItems([make_item(77, "request_to_me")]), llm=llm or FakeLLM([]))
    deps.tools = tools or FakeToolBox()
    deps.llm = deps.report_deps.llm
    deps.settings = make_settings()
    deps.drafts = FakeDrafts(_TARGET, _CTX)  # type: ignore[assignment]
    deps.forwards = forwards
    return deps


def _data(kb: object) -> list[list[str]]:
    assert isinstance(kb, InlineKeyboardMarkup)
    return [[b.callback_data or "" for b in row] for row in kb.inline_keyboard]


async def test_forward_matched_menu() -> None:
    fw = FakeForwards(MATCH)
    calls = await _feed(_fdeps(fw), forward_update("пришлёшь  накладную?", origin=PETYA))
    assert len(calls) == 1
    send = calls[0]
    assert isinstance(send, SendMessage)
    assert send.reply_parameters is not None and send.reply_parameters.message_id == 2
    assert send.text == "Нашла в «Петя Иванов», 14.11 14:00."
    assert _data(send.reply_markup) == [
        [FwdCb(a="item").pack(), FwdCb(a="remind").pack()],
        [FwdCb(a="draft").pack(), FwdCb(a="ctx").pack()],
    ]
    assert fw.asked == [(500, False, AT, "пришлёшь  накладную?")]
    # своё сообщение — from_owner; подпись к медиа — тоже текст
    own = MessageOriginUser(date=AT, sender_user=User(id=OWNER, is_bot=False, first_name="Алекс"))
    await _feed(_fdeps(fw), forward_update("завтра пришлю", origin=own, caption=True))
    assert fw.asked[-1][1:] == (True, AT, "завтра пришлю")
    # кнопки влезают в 64 байта
    for d in (FwdCb(a="remind").pack(), FwdCb(a="rem", h=168).pack()):
        assert len(d.encode()) <= 64


async def test_forward_unmatched_offers_draft_and_context() -> None:
    channel = MessageOriginChannel(
        date=AT, chat=Chat(id=-100777, type="channel", title="Новости"), message_id=5
    )
    group = MessageOriginChat(date=AT, sender_chat=Chat(id=-100888, type="supergroup", title="Г"))
    for origin in (None, channel, group):
        fw = FakeForwards(None)
        calls = await _feed(_fdeps(fw), forward_update("что-то", origin=origin))
        send = calls[0]
        assert isinstance(send, SendMessage)
        assert send.text == "Не нашла это сообщение в переписке, которую читаю."
        assert _data(send.reply_markup) == [[FwdCb(a="draft").pack(), FwdCb(a="ctx").pack()]]
        assert fw.asked[0][:2] == (None, False)  # отправитель неизвестен
    # медиа без текста от скрытого — тоже «не нашла», без падения
    fw = FakeForwards(None)
    calls = await _feed(_fdeps(fw), forward_update(None))
    assert calls[0].text.startswith("Не нашла")  # type: ignore[attr-defined]
    assert fw.asked[0][3] == ""


async def test_forward_without_wiring_says_so() -> None:
    tools = FakeToolBox()
    deps = _qdeps(tools, FakeLLM([]))
    calls = await _feed(deps, forward_update("переслано"))
    assert calls[0].text == "Пересланные сообщения появятся вместе с поиском."  # type: ignore[attr-defined]
    assert tools.calls == []


async def test_forward_button_without_original() -> None:
    fw = FakeForwards(MATCH)
    deps = _fdeps(fw)
    plain = forwarded("текст").model_copy(update={"forward_origin": None})
    for reply_to in (None, plain):
        for a in ("item", "remind", "draft", "ctx"):
            calls = await _feed(deps, callback_update(FwdCb(a=a).pack(), reply_to=reply_to))
            assert len(calls) == 1 and isinstance(calls[0], AnswerCallbackQuery)
            assert calls[0].text == "Перешли сообщение ещё раз"
    assert fw.asked == [] and fw.created == []


async def test_forward_item_creates_and_shows_card() -> None:
    fw = FakeForwards(MATCH)
    llm = FakeLLM([_ITEM])
    deps = _fdeps(fw, llm)
    orig = forwarded("пришлёшь накладную?", origin=PETYA)
    calls = await _feed(deps, callback_update(FwdCb(a="item").pack(), reply_to=orig))
    assert isinstance(calls[0], AnswerCallbackQuery)
    card = calls[1]
    assert isinstance(card, SendMessage) and card.text.startswith("<b>Просят меня</b>")
    assert card.reply_parameters is not None and card.reply_parameters.message_id == 2
    assert ItemCb(a="done", id=77).pack() in sum(_data(card.reply_markup), [])
    m, fi, remind = fw.created[0]
    assert m == MATCH and remind is None
    assert (fi.type, fi.text, fi.due_date) == (
        "request_to_me",
        "Прислать Пете накладную",
        date(2026, 11, 16),
    )
    req = llm.requests[0]
    assert req.task == "forward_item" and "Сегодня: суббота, 14.11.2026" in req.user
    # второй раз — тот же пункт, без модели
    calls = await _feed(deps, callback_update(FwdCb(a="item").pack(), reply_to=orig))
    assert llm.calls == 1 and calls[1].text.startswith("<b>Просят меня</b>")  # type: ignore[attr-defined]

    # найдено, но эпизода ещё нет — «не разобрано»
    for a in ("item", "rem", "remind"):
        fw = FakeForwards(ForwardMatch(500, 7, None, "Петя Иванов", "private", False, AT))
        calls = await _feed(_fdeps(fw), callback_update(FwdCb(a=a).pack(), reply_to=orig))
        assert len(calls) == 1
        assert calls[0].text == "Сообщение ещё не разобрано, попробуй через минуту"  # type: ignore[attr-defined]
        assert fw.created == []
    # не найдено — пункт не сделать
    fw = FakeForwards(None)
    calls = await _feed(_fdeps(fw), callback_update(FwdCb(a="item").pack(), reply_to=orig))
    assert len(calls) == 1 and fw.created == []


async def test_forward_remind_tomorrow_9(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    fw = FakeForwards(MATCH)
    deps = _fdeps(fw, FakeLLM([LLMError("no_key")]))
    orig = forwarded("пришлёшь накладную?", origin=PETYA)
    calls = await _feed(deps, callback_update(FwdCb(a="remind").pack(), reply_to=orig))
    menu = calls[1]
    assert isinstance(menu, EditMessageText) and menu.message_id == 7
    assert _data(menu.reply_markup) == [
        [FwdCb(a="rem", h=3).pack(), FwdCb(a="rem", h=0).pack()],
        [FwdCb(a="rem", h=72).pack(), FwdCb(a="rem", h=168).pack()],
        [FwdCb(a="back").pack()],
    ]
    calls = await _feed(deps, callback_update(FwdCb(a="rem", h=0).pack(), reply_to=orig))
    _, fi, remind = fw.created[0]
    assert remind == datetime(2026, 11, 15, 6, 0, tzinfo=UTC)  # завтра 09:00 по Москве
    # модели нет — запасной пункт: чужое сообщение → «Просят меня», текст — начало сообщения
    assert (fi.type, fi.text, fi.due_date) == ("request_to_me", "пришлёшь накладную?", None)
    sent = [c for c in calls if isinstance(c, SendMessage)]
    assert sent and sent[0].text.startswith("Напомню 15.11 в 09:00")
    back = [c for c in calls if isinstance(c, EditMessageText)]
    assert back and back[0].text.startswith("Нашла в «Петя Иванов»")  # меню вернулось
    calls = await _feed(deps, callback_update(FwdCb(a="rem", h=3).pack(), reply_to=orig))
    assert fw.created[-1][2] == NOW + timedelta(hours=3)
    assert any((getattr(c, "text", None) or "").startswith("Напомню 14.11 в 18:00") for c in calls)
    for h, delta in ((72, timedelta(days=3)), (168, timedelta(days=7))):
        await _feed(deps, callback_update(FwdCb(a="rem", h=h).pack(), reply_to=orig))
        assert fw.created[-1][2] == NOW + delta
    n = len(fw.created)
    calls = await _feed(deps, callback_update(FwdCb(a="rem", h=5).pack(), reply_to=orig))
    assert len(fw.created) == n and len(calls) == 1  # подделанные часы — ничего
    calls = await _feed(deps, callback_update(FwdCb(a="back").pack(), reply_to=orig))
    assert calls[1].text.startswith("Нашла в «Петя Иванов»")  # type: ignore[attr-defined]
    assert "накладн" not in caplog.text


async def test_forward_draft_matched_and_unmatched() -> None:
    fw = FakeForwards(MATCH)
    deps = _fdeps(fw, FakeLLM([_REPLY]))
    orig = forwarded("пришлёшь накладную?", origin=PETYA)
    calls = await _feed(deps, callback_update(FwdCb(a="draft").pack(), reply_to=orig))
    assert isinstance(calls[0], AnswerCallbackQuery)
    assert isinstance(calls[1], SendMessage) and calls[1].text == "Готовлю черновик…"
    assert calls[1].reply_parameters is not None and calls[1].reply_parameters.message_id == 2
    edit = calls[2]
    assert isinstance(edit, EditMessageText)
    assert edit.text.startswith("<b>Черновик ответа · Петя Иванов</b>")
    assert "<pre>пришлю в четверг &lt;ок&gt;</pre>" in edit.text
    assert _data(edit.reply_markup) == [[FwdCb(a="draft").pack()]]
    assert deps.drafts.asked == [(500, AT, 30, 25)]  # type: ignore[union-attr]

    llm = FakeLLM([_REPLY])
    fw = FakeForwards(None)
    deps = _fdeps(fw, llm)
    hidden = forwarded("когда созвон?")
    calls = await _feed(deps, callback_update(FwdCb(a="draft").pack(), reply_to=hidden))
    assert calls[2].text.startswith("<b>Черновик ответа · Кто-то</b>")  # type: ignore[attr-defined]
    assert deps.drafts.asked == []  # type: ignore[union-attr]
    assert "когда созвон?" in llm.requests[0].user

    # медиа без текста — черновик не на что
    calls = await _feed(deps, callback_update(FwdCb(a="draft").pack(), reply_to=forwarded(None)))
    assert len(calls) == 1 and calls[0].text == "В сообщении нет текста"  # type: ignore[attr-defined]


async def test_forward_context_runs_agent(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    tools = FakeToolBox(hits=[make_hit(11, text="накладная")])
    llm = FakeLLM([_step(answer="Петя просит накладную [S1].")])
    deps = _fdeps(FakeForwards(MATCH), llm, tools)
    orig = forwarded("пришлёшь накладную?", origin=PETYA)
    calls = await _feed(deps, callback_update(FwdCb(a="ctx").pack(), reply_to=orig))
    assert isinstance(calls[1], SendMessage) and calls[1].text == "Ищу…"
    assert calls[2].text.startswith("Петя просит накладную")  # type: ignore[attr-defined]
    user = llm.requests[0].user
    assert "Что это за сообщение, о чём речь и что от меня ждут?" in user
    assert "пришлёшь накладную?" in user and "Петя" in user
    assert "Петя Иванов" in user and "chat_id 500" in user and "эпизод 11" in user
    # без модели — найденные по тексту места
    deps = _fdeps(FakeForwards(None), FakeLLM([LLMError("no_key")]), tools)
    calls = await _feed(deps, callback_update(FwdCb(a="ctx").pack(), reply_to=orig))
    assert calls[2].text.startswith("Модель сейчас недоступна. Вот что нашла:")  # type: ignore[attr-defined]
    assert tools.calls[-1][0] == "search"
    assert "накладн" not in caplog.text


async def test_forward_double_press_prepares_once() -> None:
    import asyncio  # noqa: PLC0415

    gate = asyncio.Event()

    class Slow(FakeLLM):
        async def complete(self, req):  # type: ignore[no-untyped-def,override]
            await gate.wait()
            return await super().complete(req)

    llm = Slow([_REPLY, _REPLY])
    deps = _fdeps(FakeForwards(MATCH), llm)
    bot, session = make_bot()
    dp = make_dispatcher(deps, OWNER)
    upd = callback_update(FwdCb(a="draft").pack(), reply_to=forwarded("x", origin=PETYA))
    first = asyncio.create_task(dp.feed_update(bot, upd))  # type: ignore[arg-type]
    await asyncio.sleep(0.05)
    await dp.feed_update(bot, upd)  # type: ignore[arg-type]
    answers = [c.text for c in session.calls if isinstance(c, AnswerCallbackQuery)]
    assert answers[-1] == "Уже готовлю" and llm.calls == 0
    gate.set()
    await first
    assert llm.calls == 1


async def test_stranger_forward_gets_no_reply() -> None:
    fw = FakeForwards(MATCH)
    calls = await _feed(
        _fdeps(fw),
        forward_update("x", uid=STRANGER, origin=PETYA),
        callback_update(FwdCb(a="item").pack(), uid=STRANGER, reply_to=forwarded("x")),
    )
    assert calls == [] and fw.asked == []


async def test_watch_loop_sends_due_reminders(caplog: pytest.LogCaptureFixture) -> None:
    import asyncio  # noqa: PLC0415

    from fakes import FakeOps  # noqa: PLC0415

    from diane.bot.__main__ import watch_loop  # noqa: PLC0415
    from diane.notify import Delivery  # noqa: PLC0415

    caplog.set_level(logging.DEBUG)
    reminders = FakeReminders([make_item(5, "request_to_me", "snoozed"), make_item(6)])
    sent: list[tuple[str, object]] = []
    results = [Delivery(True, 1, False), Delivery(False, None, False), Delivery(True, 2, False)]

    class N:
        async def send_rich(self, text: str, keyboard: object = None) -> int | None:
            return 1

        async def send_checked(self, text: str, keyboard: object = None) -> Delivery:
            sent.append((text, keyboard))
            return results.pop(0)

    rounds = 0

    async def sleep(_: float) -> None:
        nonlocal rounds
        rounds += 1
        if rounds == 3:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await watch_loop(
            FakeOps({"worker": NOW}),
            N(),  # type: ignore[arg-type]
            make_settings(),
            clock=lambda: NOW,
            sleep=sleep,
            reminders=reminders,
            sender=N(),  # type: ignore[arg-type]
        )
    # 5 ушёл сразу, 6 — со второго круга; третий круг — пусто
    assert [i for i, _ in reminders.marked] == [5, 6]
    assert len(sent) == 3
    text, kb = sent[0]
    assert text.startswith("⏰ <b>Напоминание</b>\n\n<b>Просят меня</b>")
    assert any(b.data == ItemCb(a="done", id=5).pack() for row in kb for b in row)  # type: ignore[attr-defined]
    assert "пункт 5" not in caplog.text


async def test_forwarded_command_text_is_forward() -> None:
    fw = FakeForwards(None)
    calls = await _feed(_fdeps(fw), forward_update("/today"))
    assert len(calls) == 1 and calls[0].text.startswith("Не нашла")  # type: ignore[attr-defined]
    assert fw.asked and fw.asked[0][3] == "/today"


async def test_forward_item_reuses_existing_analysis_item() -> None:
    """Разбор уже сделал пункт из этого сообщения — карточка этого пункта, модель не зовём."""
    fw = FakeForwards(MATCH)
    fw.existing = 5
    llm = FakeLLM([])
    deps = _fdeps(fw, llm)
    deps.items = FakeItems([make_item(5, "request_to_me")])
    orig = forwarded("пришлёшь накладную?", origin=PETYA)
    calls = await _feed(deps, callback_update(FwdCb(a="item").pack(), reply_to=orig))
    assert llm.calls == 0
    assert ItemCb(a="done", id=5).pack() in sum(_data(calls[1].reply_markup), [])  # type: ignore[attr-defined]
    calls = await _feed(deps, callback_update(FwdCb(a="rem", h=3).pack(), reply_to=orig))
    assert llm.calls == 0 and fw.created[-1][2] == NOW + timedelta(hours=3)


async def test_forward_replies_survive_deleted_original() -> None:
    """Алекс удалил пересланное — ответ всё равно уходит (без реплая)."""
    fw = FakeForwards(MATCH)
    deps = _fdeps(fw, FakeLLM([_ITEM]))
    calls = await _feed(deps, forward_update("x", origin=PETYA))
    orig = forwarded("x", origin=PETYA)
    calls += await _feed(deps, callback_update(FwdCb(a="item").pack(), reply_to=orig))
    sends = [c for c in calls if isinstance(c, SendMessage)]
    assert len(sends) == 2
    for c in sends:
        assert c.reply_parameters is not None
        assert c.reply_parameters.allow_sending_without_reply is True


# --- правки по финальному ревью: напоминания, «завтра в 9», альбомы, ошибки пересылки ---

from diane.bot.__main__ import send_reminders  # noqa: E402
from diane.bot.handlers import remind_time  # noqa: E402
from diane.notify import Delivery  # noqa: E402


class _PoisonSender:
    """Отправка: на пункте `bad` падает неожиданной ошибкой, остальные уходят."""

    def __init__(self, bad: int) -> None:
        self.bad = bad
        self.texts: list[str] = []

    async def send_checked(self, text: str, keyboard: object = None) -> Delivery:
        self.texts.append(text)
        if f"пункт {self.bad}" in text:
            raise RuntimeError("секретный текст переписки")
        return Delivery(True, 1, False)


async def test_poison_reminder_does_not_block_others(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    rem = FakeReminders([make_item(5), make_item(6), make_item(7)])
    sender = _PoisonSender(bad=5)
    failures: dict[int, int] = {}
    sent = await send_reminders(rem, sender, MSK, NOW, failures=failures)  # type: ignore[arg-type]
    assert sent == 2 and [i for i, _ in rem.marked] == [6, 7]
    assert "пункт 5, ошибка RuntimeError" in caplog.text
    assert "секретный" not in caplog.text and "Петя" not in caplog.text
    # круги 2 и 3: пункт 5 всё ещё падает; после третьего неудачного — помечен и больше не шлётся
    await send_reminders(rem, sender, MSK, NOW, failures=failures)  # type: ignore[arg-type]
    assert [i for i, _ in rem.marked] == [6, 7]
    await send_reminders(rem, sender, MSK, NOW, failures=failures)  # type: ignore[arg-type]
    assert [i for i, _ in rem.marked] == [6, 7, 5]
    before = len(sender.texts)
    await send_reminders(rem, sender, MSK, NOW, failures=failures)  # type: ignore[arg-type]
    assert len(sender.texts) == before


def test_remind_tomorrow_morning_boundary() -> None:
    def at(h: int, m: int, day: int = 15) -> datetime:
        return datetime(2026, 11, day, h, m, tzinfo=MSK).astimezone(UTC)

    nine = lambda d: datetime(2026, 11, d, 9, 0, tzinfo=MSK)  # noqa: E731
    assert remind_time(0, at(0, 30), MSK) == nine(15)  # после полуночи — сегодня
    assert remind_time(0, at(4, 59), MSK) == nine(15)
    assert remind_time(0, at(5, 0), MSK) == nine(16)  # с 5:00 — завтра
    assert remind_time(0, at(15, 0), MSK) == nine(16)
    assert remind_time(3, at(1, 0), MSK) == at(4, 0)


async def test_album_forward_gets_one_menu() -> None:
    fw = FakeForwards(None)
    deps = _fdeps(fw)
    ups = [
        forward_update(None, media_group_id="alb1", message_id=10 + n, caption=False)
        for n in range(3)
    ]
    other = forward_update(None, media_group_id="alb2", message_id=20)
    calls = await _feed(deps, *ups, other, forward_update("отдельное", message_id=30))
    texts = [c.text for c in calls if hasattr(c, "text") and c.text]  # type: ignore[attr-defined]
    assert len(texts) == 3 and len(fw.asked) == 3  # альбом 1, альбом 2, одиночное


async def test_album_group_answered_again_after_ttl() -> None:
    fw = FakeForwards(None)
    now = [NOW]
    deps = _fdeps(fw)
    deps.clock = lambda: now[0]
    bot, session = make_bot()
    dp = make_dispatcher(deps, OWNER)
    up = forward_update(None, media_group_id="alb1")
    await dp.feed_update(bot, up)  # type: ignore[arg-type]
    await dp.feed_update(bot, up)  # type: ignore[arg-type]
    assert len(fw.asked) == 1
    now[0] = NOW + timedelta(minutes=1)
    await dp.feed_update(bot, up)  # type: ignore[arg-type]
    assert len(fw.asked) == 2


class _BrokenForwards(FakeForwards):
    async def match_forward(self, *a: object, **k: object) -> ForwardMatch | None:  # type: ignore[override]
        raise RuntimeError("секретный текст переписки")


async def test_forward_db_error_replies_and_answers_callback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    deps = _fdeps(_BrokenForwards())
    calls = await _feed(
        deps,
        forward_update("x", origin=PETYA),
        callback_update(FwdCb(a="item").pack(), reply_to=forwarded("x", origin=PETYA)),
    )
    msgs = [c for c in calls if isinstance(c, SendMessage)]
    assert len(msgs) == 1 and msgs[0].text == "Не получилось, попробуй ещё раз"  # type: ignore[attr-defined]
    answers = [c.text for c in calls if isinstance(c, AnswerCallbackQuery)]
    assert answers == ["Не получилось, попробуй ещё раз"]
    assert "RuntimeError" in caplog.text and "секретный" not in caplog.text
