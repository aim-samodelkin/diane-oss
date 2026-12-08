"""Черновик ответа: запрос к модели, повтор, недоступность, сбор данных, логи."""

import json
import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fakes import FakeDrafts, FakeLLM, FakeSpendRepo, FakeToolBox, make_hit, make_settings

from diane.agent.draft import (
    DraftInput,
    DraftUnavailable,
    build_request,
    draft_for_chat,
    draft_for_item,
    draft_for_text,
    make_draft,
)
from diane.agent.types import Draft, DraftContext, EpisodeLine, ItemTarget
from diane.llm.budget import Budget, BudgetedLLM
from diane.llm.types import LLMError, Priority

NOW = datetime(2026, 11, 15, 9, 0, tzinfo=UTC)
MSK = ZoneInfo("Europe/Moscow")


def line(i: int, who: str, text: str) -> EpisodeLine:
    return EpisodeLine(i, NOW - timedelta(hours=10 - i), who, text, None)


def make_input(**kw: object) -> DraftInput:
    base: dict[str, object] = {
        "chat_title": "Олег Петров",
        "person_name": "Олег Петров",
        "is_private": True,
        "messages": [
            line(1, "Олег Петров", "когда пришлёте накладную?"),
            line(2, "Алекс", "щас гляну"),
        ],
        "card_text": "Кто: поставщик пиломатериалов",
        "similar": ["Обсуждали сроки поставки на декабрь"],
        "style": ["ок", "щас гляну, отпишу", "да, давай завтра"],
        "target": "Пришлёшь накладную до пятницы?",
    }
    base.update(kw)
    return DraftInput(**base)  # type: ignore[arg-type]


def reply(draft: str = "пришлю в четверг", note: str = "") -> str:
    return json.dumps({"draft": draft, "note": note}, ensure_ascii=False)


def budgeted(fake: FakeLLM, daily: str = "0.3") -> BudgetedLLM:
    spend = FakeSpendRepo(lambda: NOW)
    budget = Budget(spend, Decimal(daily), Decimal("10"), Decimal("0.05"), MSK, lambda: NOW)
    return BudgetedLLM(fake, budget, spend)


def test_draft_request_has_style_and_target() -> None:
    s = make_settings()
    req = build_request(make_input(), s)
    assert req.task == "draft" and req.model == s.llm_model_draft
    assert req.max_tokens == 800 and req.temperature == 0.4 and not req.reasoning
    assert req.system == (Path("prompts") / "reply_draft.md").read_text(encoding="utf-8")
    assert set(req.schema["properties"]) == {"draft", "note"}
    assert req.schema["required"] == ["draft", "note"]
    for want in (
        "Олег Петров",
        "Кто: поставщик пиломатериалов",
        "- щас гляну, отпишу",
        "Обсуждали сроки поставки на декабрь",
        "Алекс: щас гляну",
        "Олег Петров: когда пришлёте накладную?",
        "Пришлёшь накладную до пятницы?",
    ):
        assert want in req.user
    assert req.user.index("Образцы стиля") < req.user.index("Последние сообщения")
    assert req.user.rstrip().endswith("Пришлёшь накладную до пятницы?")


def test_draft_request_without_history() -> None:
    inp = make_input(messages=[], card_text=None, similar=[], style=[], target=None)
    user = build_request(inp, make_settings()).user
    assert "Образцов нет" in user and "Карточки нет" in user
    assert "Последние сообщения" not in user


async def test_draft_ok_and_cost() -> None:
    fake = FakeLLM([reply("пришлю в четверг", "проверь, будет ли накладная к четвергу")])
    d = await make_draft(make_input(), budgeted(fake), make_settings())
    assert d == Draft(
        "пришлю в четверг", "проверь, будет ли накладная к четвергу", Decimal("0.001")
    )
    assert fake.requests[0].task == "draft"


async def test_draft_retry_and_unavailable() -> None:
    s = make_settings()
    # не по схеме → один повтор; цена обеих попыток
    fake = FakeLLM(["не json", reply()])
    d = await make_draft(make_input(), budgeted(fake), s)
    assert d.text == "пришлю в четверг" and d.cost == Decimal("0.002") and fake.calls == 2
    # пустой черновик — тоже не годится
    fake = FakeLLM([reply(" "), reply("ок")])
    assert (await make_draft(make_input(), budgeted(fake), s)).text == "ок"
    # два раза подряд плохо
    fake = FakeLLM(["x", "y"])
    with pytest.raises(DraftUnavailable) as e:
        await make_draft(make_input(), budgeted(fake), s)
    assert e.value.kind == "error" and fake.calls == 2
    # ошибка модели не системная — повтор, потом error
    fake = FakeLLM([LLMError("bad_response"), LLMError("bad_response")])
    with pytest.raises(DraftUnavailable) as e:
        await make_draft(make_input(), budgeted(fake), s)
    assert e.value.kind == "error" and fake.calls == 2
    # нет ключа — сразу unavailable, без повтора
    fake = FakeLLM([LLMError("no_key")])
    with pytest.raises(DraftUnavailable) as e:
        await make_draft(make_input(), budgeted(fake), s)
    assert e.value.kind == "unavailable" and fake.calls == 1
    # бюджет
    fake = FakeLLM([reply()])
    with pytest.raises(DraftUnavailable) as e:
        await make_draft(make_input(), budgeted(fake, daily="0"), s)
    assert e.value.kind == "budget" and fake.calls == 0


async def test_draft_uses_user_priority() -> None:
    seen: list[Priority] = []

    class Spy:
        async def complete(self, req: object, priority: Priority) -> object:
            seen.append(priority)
            return await FakeLLM([reply()]).complete(req)  # type: ignore[arg-type]

    await make_draft(make_input(), Spy(), make_settings())  # type: ignore[arg-type]
    assert seen == [Priority.USER]


async def test_draft_text_is_clipped() -> None:
    long = "а" * 5000
    d = await make_draft(make_input(), budgeted(FakeLLM([reply(long, long)])), make_settings())
    assert len(d.text) <= 2000 and len(d.note) <= 500


TARGET = ItemTarget(7, "request_to_me", "Олег просит накладную до пятницы", "open", 501, 11, NOW)
CTX = DraftContext(
    "Олег Петров",
    "private",
    "Олег Петров",
    [line(1, "Олег Петров", "пришлёшь накладную?")],
    "Кто: поставщик",
    ["ок", "щас гляну"],
)


async def test_draft_for_item_collects_context_and_excludes_own_episode() -> None:
    hits = [make_hit(11, "свой эпизод"), *(make_hit(20 + i, f"похожий {i}") for i in range(4))]
    tools = FakeToolBox(hits=hits)
    repo = FakeDrafts(TARGET, CTX)
    fake = FakeLLM([reply()])
    s = make_settings(draft_style_samples=7, draft_context_messages=9)
    d = await draft_for_item(7, tools, repo, budgeted(fake), s)
    assert d.text == "пришлю в четверг"
    assert repo.asked == [(501, NOW, 9, 7)]
    assert tools.calls == [("search", ("Олег просит накладную до пятницы", None, 501, None, None))]
    user = fake.requests[0].user
    assert "свой эпизод" not in user
    assert "похожий 0" in user and "похожий 2" in user and "похожий 3" not in user
    assert "Олег просит накладную до пятницы" in user and "щас гляну" in user


async def test_draft_for_item_survives_search_failure_and_missing_item() -> None:
    class Broken(FakeToolBox):
        async def search(self, *a: object, **kw: object) -> object:  # type: ignore[override]
            raise RuntimeError("текст переписки")

    fake = FakeLLM([reply()])
    await draft_for_item(7, Broken(), FakeDrafts(TARGET, CTX), budgeted(fake), make_settings())
    assert "Похожие" not in fake.requests[0].user
    with pytest.raises(LookupError):
        await draft_for_item(
            7, FakeToolBox(), FakeDrafts(None, CTX), budgeted(fake), make_settings()
        )
    with pytest.raises(LookupError):
        await draft_for_item(
            7, FakeToolBox(), FakeDrafts(TARGET, None), budgeted(fake), make_settings()
        )


async def test_draft_for_chat_and_text_for_forwards() -> None:
    # пересланное сообщение найдено в базе: контекст чата до него, цель — его текст
    fake = FakeLLM([reply()])
    repo = FakeDrafts(None, CTX)
    s = make_settings()
    await draft_for_chat(501, "когда будет накладная?", NOW, FakeToolBox(), repo, budgeted(fake), s)
    assert repo.asked == [(501, NOW, 30, 25)]
    assert "когда будет накладная?" in fake.requests[0].user
    # не нашлось: только текст и имя отправителя, без истории
    fake = FakeLLM([reply()])
    d = await draft_for_text("сколько стоит доставка?", "Анна К.", budgeted(fake), s)
    assert d.text
    user = fake.requests[0].user
    assert "Анна К." in user and "сколько стоит доставка?" in user
    assert "Последние сообщения" not in user and "Образцов нет" in user


async def test_draft_log_has_no_texts(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)

    class Broken(FakeToolBox):
        async def search(self, *a: object, **kw: object) -> object:  # type: ignore[override]
            raise RuntimeError("секретный текст")

    fake = FakeLLM(["не json", reply("СЕКРЕТНЫЙ ЧЕРНОВИК")])
    await draft_for_item(7, Broken(), FakeDrafts(TARGET, CTX), budgeted(fake), make_settings())
    assert caplog.text
    for secret in ("секретный", "СЕКРЕТНЫЙ", "накладн", "Олег"):
        assert secret not in caplog.text
