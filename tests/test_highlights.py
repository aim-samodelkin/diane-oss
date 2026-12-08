import json
from datetime import UTC, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from fakes import FakeLLM, FakeSpendRepo, make_settings

from diane.config import Settings
from diane.llm.budget import Budget, BudgetedLLM
from diane.llm.types import LLMError
from diane.reports.highlights import TASK, summarize
from diane.views import EpisodeBrief

NOW = datetime(2026, 11, 14, 18, 0, tzinfo=UTC)


def _settings() -> Settings:
    return make_settings()


def _eps(n: int = 4) -> list[EpisodeBrief]:
    return [
        EpisodeBrief(i, f"чат {i}", 3 - i % 3, f"кратко {i}", "причина") for i in range(1, n + 1)
    ]


def _llm(fake: FakeLLM, spent: Decimal = Decimal(0)) -> BudgetedLLM:
    repo = FakeSpendRepo(lambda: NOW)
    if spent:
        repo.add_spent(NOW, str(spent))
    budget = Budget(
        repo,
        daily=Decimal("0.30"),
        monthly=Decimal("10"),
        reserve=Decimal("0.05"),
        tz=ZoneInfo("Europe/Moscow"),
        clock=lambda: NOW,
    )
    return BudgetedLLM(fake, budget, repo)


def _reply(*pairs: tuple[int, str]) -> str:
    return json.dumps({"items": [{"episode_id": e, "text": t} for e, t in pairs]})


async def test_lines_from_model() -> None:
    fake = FakeLLM([_reply((1, "Петя: поставка 20-го"), (2, "Аня ждёт договор"))])
    lines, model, cost = await summarize(_eps(), _llm(fake), _settings())
    assert lines == ["Петя: поставка 20-го", "Аня ждёт договор"]
    assert model is not None and cost == Decimal("0.001")
    req = fake.requests[0]
    assert req.task == TASK
    assert "[1] чат 1" in req.user


async def test_unknown_episode_ids_dropped() -> None:
    fake = FakeLLM([_reply((1, "да"), (99, "выдумка"))])
    lines, _, _ = await summarize(_eps(), _llm(fake), _settings())
    assert lines == ["да"]


async def test_at_most_five() -> None:
    fake = FakeLLM([_reply(*[(1, f"строка {i}") for i in range(8)])])
    lines, _, _ = await summarize(_eps(), _llm(fake), _settings())
    assert len(lines) == 5


async def test_no_episodes_no_call() -> None:
    fake = FakeLLM([])
    assert await summarize([], _llm(fake), _settings()) == ([], None, Decimal(0))
    assert fake.calls == 0


async def test_fallback_on_llm_error(caplog: pytest.LogCaptureFixture) -> None:
    fake = FakeLLM([LLMError("http_500")])
    lines, model, _ = await summarize(_eps(), _llm(fake), _settings())
    assert lines == ["чат 1: кратко 1", "чат 2: кратко 2", "чат 3: кратко 3"]
    assert model is None
    assert "кратко" not in caplog.text


async def test_fallback_on_bad_json() -> None:
    fake = FakeLLM(["не json"])
    lines, model, cost = await summarize(_eps(2), _llm(fake), _settings())
    assert lines == ["чат 1: кратко 1", "чат 2: кратко 2"]
    assert model is None and cost == Decimal("0.001")


async def test_fallback_on_budget() -> None:
    fake = FakeLLM([])
    lines, model, _ = await summarize(_eps(), _llm(fake, spent=Decimal("0.30")), _settings())
    assert len(lines) == 3 and model is None
    assert fake.calls == 0


async def test_priority_user() -> None:
    # фоновый лимит (0.25) исчерпан, итог — задача Алекса: вызов идёт
    fake = FakeLLM([_reply((1, "x"))])
    lines, _, _ = await summarize(_eps(), _llm(fake, spent=Decimal("0.26")), _settings())
    assert lines == ["x"]
