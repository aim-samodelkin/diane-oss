"""Пункт из пересланного сообщения: модель и запасной вариант без неё."""

import json
import logging
from datetime import UTC, date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from fakes import FakeLLM, FakeSpendRepo, make_settings

from diane.agent.forward import FALLBACK_CHARS, build_request, classify, fallback
from diane.agent.types import ForwardItem
from diane.llm.budget import Budget, BudgetedLLM
from diane.llm.types import LLMError, Priority
from diane.processing.schema import ITEM_TYPES

TODAY = date(2026, 11, 14)  # суббота
NOW = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)
MSK = ZoneInfo("Europe/Moscow")


def _reply(**kw: object) -> str:
    body = {"type": "promise_mine", "text": "Прислать Пете смету", "due": None, "due_text": None}
    body.update(kw)
    return json.dumps(body, ensure_ascii=False)


class Direct:
    """FakeLLM с приоритетом, как BudgetedLLM."""

    def __init__(self, llm: FakeLLM) -> None:
        self.llm = llm
        self.priorities: list[Priority] = []

    async def complete(self, req, priority):  # type: ignore[no-untyped-def]
        self.priorities.append(priority)
        return await self.llm.complete(req)


async def test_classify_fallback_without_model(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    s = make_settings()
    long = "  завтра   пришлю\n" + "смету " * 60
    # нет ключа — без модели: своё → «Я обещал», текст — начало сообщения без лишних пробелов
    fi = await classify(long, True, "Алекс", TODAY, Direct(FakeLLM([LLMError("no_key")])), s)
    assert fi.type == "promise_mine" and fi.due_date is None and fi.due_text is None
    assert fi.text.startswith("завтра пришлю смету") and len(fi.text) <= FALLBACK_CHARS
    assert "  " not in fi.text and fi.cost == Decimal(0)
    # чужое → «Просят меня»
    fi = fallback("пришлёшь смету?", False, "Петя")
    assert (fi.type, fi.text) == ("request_to_me", "пришлёшь смету?")
    # медиа без текста
    assert fallback("", False, "Петя").text == "Пересланное сообщение от Петя"
    assert fallback("", True, "Алекс").text == "Пересланное сообщение"
    # бюджет исчерпан
    spend = FakeSpendRepo(lambda: NOW)
    spend.add_spent(NOW, "1")
    budget = Budget(spend, Decimal("0.3"), Decimal("10"), Decimal("0.05"), MSK, lambda: NOW)
    llm = FakeLLM([])
    fi = await classify("пришлёшь смету?", False, "Петя", TODAY, BudgetedLLM(llm, budget, spend), s)
    assert fi.type == "request_to_me" and llm.calls == 0
    # не по схеме дважды — запасной вариант
    llm = FakeLLM(["не json", _reply(type="unknown")])
    fi = await classify("пришлёшь смету?", False, "Петя", TODAY, Direct(llm), s)
    assert fi.type == "request_to_me" and llm.calls == 2
    # пустой текст — модель не зовём
    llm = FakeLLM([])
    assert (await classify("", False, "Петя", TODAY, Direct(llm), s)).type == "request_to_me"
    assert llm.calls == 0
    assert "смет" not in caplog.text and "пришл" not in caplog.text


async def test_classify_with_model() -> None:
    s = make_settings()
    llm = FakeLLM(["{", _reply(text="  Прислать Пете смету  ", due="2026-11-16", due_text="в пн")])
    d = Direct(llm)
    fi = await classify("завтра пришлю смету", True, "Алекс", TODAY, d, s)
    assert fi == ForwardItem(
        "promise_mine", "Прислать Пете смету", date(2026, 11, 16), "в пн", Decimal("0.002")
    )
    assert d.priorities == [Priority.USER, Priority.USER]
    req = llm.requests[0]
    assert req.task == "forward_item" and req.model == s.llm_model_agent
    assert "Сегодня: суббота, 14.11.2026" in req.user
    assert "Автор: Владелец" in req.user
    assert "завтра пришлю смету" in req.user
    props = req.schema["properties"]
    assert set(props) == {"type", "text", "due", "due_text"}
    assert set(props["type"]["enum"]) == set(ITEM_TYPES)
    # плохая дата — без срока; длинный текст режется
    llm = FakeLLM([_reply(text="а" * 500, due="16.11")])
    fi = await classify("x", False, "Петя", TODAY, Direct(llm), s)
    assert fi.due_date is None and len(fi.text) <= 200
    # чужое: автор по имени
    req = build_request("пришлёшь?", False, "Петя", TODAY, s)
    assert "Автор: Петя" in req.user and "Автор: Владелец" not in req.user
