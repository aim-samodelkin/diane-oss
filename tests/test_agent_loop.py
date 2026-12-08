"""Агентный цикл: шаги модели, инструменты, последний шаг, повтор, бюджет, логи."""

import json
import logging
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fakes import FakeLLM, FakeSpendRepo, FakeToolBox, make_hit, make_settings

from diane.agent.loop import AgentStep, run_agent
from diane.agent.types import EpisodeDetail, EpisodeLine
from diane.llm.budget import Budget, BudgetedLLM
from diane.llm.types import LLMError

NOW = datetime(2026, 11, 15, 9, 0, tzinfo=UTC)  # воскресенье, 12:00 по Москве
MSK = ZoneInfo("Europe/Moscow")
FIELDS = ("query", "name", "kind", "person_id", "chat_id", "episode_id", "since", "until")


def call(tool: str, **kw: Any) -> dict[str, Any]:
    return {"tool": tool, **{f: kw.get(f) for f in FIELDS}}


def step(
    calls: list[dict[str, Any]] | None = None,
    answer: str | None = None,
    sources: list[str] | None = None,
) -> str:
    return json.dumps({"calls": calls or [], "answer": answer, "sources": sources or []})


def budgeted(fake: FakeLLM, daily: str = "0.3") -> BudgetedLLM:
    spend = FakeSpendRepo(lambda: NOW)
    budget = Budget(spend, Decimal(daily), Decimal("10"), Decimal("0.05"), MSK, lambda: NOW)
    return BudgetedLLM(fake, budget, spend)


async def test_loop_calls_tools_then_answers() -> None:
    tools = FakeToolBox(hits=[make_hit(episode_id=11)])
    fake = FakeLLM(
        [
            step([call("search", query="поставка плитки", since="2026-10-01", until="2026-10-31")]),
            step(answer="Решили везти в четверг [S1].", sources=["S1"]),
        ]
    )
    a = await run_agent("Что решили с плиткой?", tools, budgeted(fake), make_settings(), NOW)
    assert a.stop == "answer" and a.steps == 2 and a.episodes == 1
    assert a.text == "Решили везти в четверг [S1]."
    assert tools.calls == [
        ("search", ("поставка плитки", None, None, date(2026, 10, 1), date(2026, 10, 31)))
    ]
    assert [s.ref for s in a.sources] == ["S1"]
    assert a.sources[0].episode_id == 11 and a.sources[0].link == "https://t.me/c/123/45"
    assert a.cost == Decimal("0.002")
    first, second = fake.requests
    assert first.task == "agent" and first.max_tokens == 1500 and not first.reasoning
    assert first.model == make_settings().llm_model_agent
    assert "воскресенье, 15.11.2026" in first.user and "Что решили с плиткой?" in first.user
    assert "[S1]" in second.user and "эпизод 11" in second.user
    assert AgentStep.model_validate_json(step()).calls == []


async def test_loop_numbers_sources_across_steps() -> None:
    detail = EpisodeDetail(
        id=11,
        chat_id=501,
        chat_title="Петя",
        chat_kind="private",
        start_at=NOW,
        end_at=NOW,
        summary="Договорились",
        messages=[EpisodeLine(1, NOW, "Петя", "Привезу в четверг", None)],
    )
    tools = FakeToolBox(hits=[make_hit(11), make_hit(12)], episodes={11: detail})
    fake = FakeLLM(
        [
            step([call("search", query="плитка")]),
            step([call("episode", episode_id=11)]),
            step(answer="Петя привезёт [S3], обсуждали [S1].", sources=["S3", "S1", "S7"]),
        ]
    )
    a = await run_agent("когда плитка?", tools, budgeted(fake), make_settings(), NOW)
    assert [s.ref for s in a.sources] == ["S3", "S1"]
    assert a.sources[0].quote == "Привезу в четверг" and a.sources[0].chat_kind == "private"
    assert a.episodes == 2


async def test_loop_forces_answer_on_last_step() -> None:
    tools = FakeToolBox(hits=[make_hit()])
    s = make_settings(agent_max_steps=2)
    fake = FakeLLM(
        [step([call("search", query="плитка")]), step([call("search", query="ещё раз")])]
    )
    a = await run_agent("вопрос", tools, budgeted(fake), s, NOW)
    assert a.stop == "steps" and a.steps == 2 and a.text == ""
    assert len(tools.calls) == 1
    assert "Инструменты больше нельзя, ответь по найденному" in fake.requests[1].user
    assert "Инструменты больше нельзя" not in fake.requests[0].user

    fake = FakeLLM(
        [
            step([call("search", query="плитка")]),
            step([call("search", query="снова")], answer="В четверг [S1]", sources=["S1"]),
        ]
    )
    tools = FakeToolBox(hits=[make_hit()])
    a = await run_agent("вопрос", tools, budgeted(fake), s, NOW)
    assert a.stop == "answer" and len(tools.calls) == 1 and a.text == "В четверг [S1]"


async def test_loop_retries_bad_json_once() -> None:
    fake = FakeLLM(["не json", step(answer="Ничего не нашла.")])
    a = await run_agent("вопрос", FakeToolBox(), budgeted(fake), make_settings(), NOW)
    assert a.stop == "answer" and fake.calls == 2 and a.sources == []

    unknown_tool = json.dumps({"calls": [call("send_message")], "answer": None, "sources": []})
    fake = FakeLLM([unknown_tool, "{}"])
    a = await run_agent("вопрос", FakeToolBox(), budgeted(fake), make_settings(), NOW)
    assert a.stop == "error" and fake.calls == 2 and a.text == ""


async def test_loop_truncated_reply_is_retried() -> None:
    fake = FakeLLM([LLMError("truncated"), step(answer="Ок")])
    a = await run_agent("вопрос", FakeToolBox(), budgeted(fake), make_settings(), NOW)
    assert a.stop == "answer" and fake.calls == 2


async def test_loop_unknown_args_become_error_line() -> None:
    tools = FakeToolBox()
    fake = FakeLLM(
        [
            step(
                [
                    call("episode"),
                    call("search", query="плитка", since="октябрь"),
                    call("items", kind="всё"),
                ]
            ),
            step(answer="Не нашла."),
        ]
    )
    a = await run_agent("вопрос", tools, budgeted(fake), make_settings(), NOW)
    assert a.stop == "answer" and tools.calls == []
    user = fake.requests[1].user
    assert "нужен episode_id" in user
    assert "дата не в формате ГГГГ-ММ-ДД" in user
    assert "kind — mine, theirs, wait или all" in user


async def test_loop_tool_failure_is_error_line(caplog: pytest.LogCaptureFixture) -> None:
    class Broken(FakeToolBox):
        async def episode(self, episode_id: int) -> EpisodeDetail | None:
            raise RuntimeError("секретный текст")

    fake = FakeLLM([step([call("episode", episode_id=5)]), step(answer="Не нашла.")])
    with caplog.at_level(logging.DEBUG):
        a = await run_agent("вопрос", Broken(), budgeted(fake), make_settings(), NOW)
    assert a.stop == "answer"
    assert "инструмент не сработал" in fake.requests[1].user
    assert "RuntimeError" in caplog.text and "секретный" not in caplog.text


async def test_loop_caps_calls_at_three() -> None:
    tools = FakeToolBox()
    calls = [call("search", query=f"q{n}") for n in range(5)]
    fake = FakeLLM([step(calls), step(answer="Не нашла.")])
    await run_agent("вопрос", tools, budgeted(fake), make_settings(), NOW)
    assert [c[1][0] for c in tools.calls] == ["q0", "q1", "q2"]


async def test_loop_clips_tool_result() -> None:
    hits = [make_hit(i, text="слово " * 50) for i in range(40)]
    fake = FakeLLM([step([call("search", query="слово")]), step(answer="Ок")])
    s = make_settings(agent_tool_chars=1000)
    await run_agent("вопрос", FakeToolBox(hits=hits), budgeted(fake), s, NOW)
    user = fake.requests[1].user
    assert "обрезано" in user
    assert "[S1]" in user and "[S30]" not in user


async def test_loop_budget_and_no_key_stop() -> None:
    fake = FakeLLM([step(answer="x")])
    a = await run_agent("вопрос", FakeToolBox(), budgeted(fake, daily="0"), make_settings(), NOW)
    assert a.stop == "budget" and fake.calls == 0

    for kind in ("no_key", "http_503", "http_402"):
        fake = FakeLLM([LLMError(kind)])
        a = await run_agent("вопрос", FakeToolBox(), budgeted(fake), make_settings(), NOW)
        assert a.stop == "unavailable" and fake.calls == 1 and a.text == ""


async def test_loop_context_in_request() -> None:
    fake = FakeLLM([step(answer="Ок")])
    await run_agent(
        "что тут?", FakeToolBox(), budgeted(fake), make_settings(), NOW, context="Пересланное"
    )
    assert "Пересланное" in fake.requests[0].user


async def test_loop_logs_no_text(caplog: pytest.LogCaptureFixture) -> None:
    tools = FakeToolBox(hits=[make_hit(text="тайная плитка из переписки")])
    fake = FakeLLM(
        [
            "не json",
            step([call("search", query="секретный запрос")]),
            step(answer="Ответ про тайное [S1]", sources=["S1"]),
        ]
    )
    with caplog.at_level(logging.DEBUG):
        await run_agent("Мой личный вопрос", tools, budgeted(fake), make_settings(), NOW)
    text = caplog.text
    for secret in ("личный вопрос", "тайная", "секретный", "тайное"):
        assert secret not in text
    assert "вопрос: шагов 2, источников 1, эпизодов 1, стоп answer, $0.0030" in text


def test_cli_prints_numbers_only() -> None:
    from diane.agent.__main__ import main, summary_line
    from diane.agent.types import AgentAnswer, Source

    src = Source("S1", "Петя", "private", NOW, None, "тайная цитата")
    a = AgentAnswer("тайный ответ", [src], 3, Decimal("0.00123"), 2, "answer")
    assert summary_line(a) == "steps=3 sources=1 episodes=2 stop=answer cost=0.0012"
    assert main(["ask"]) == 2


async def test_loop_cites_ranges_like_render() -> None:
    tools = FakeToolBox(hits=[make_hit(11), make_hit(12), make_hit(13)])
    fake = FakeLLM(
        [step([call("search", query="плитка")]), step(answer="Так было [S1–S3].", sources=[])]
    )
    a = await run_agent("вопрос", tools, budgeted(fake), make_settings(), NOW)
    assert [s.ref for s in a.sources] == ["S1", "S2", "S3"]


async def test_loop_find_people_hints_next_tool() -> None:
    from diane.agent.types import PersonRef

    tools = FakeToolBox(people=[PersonRef(501, "Петя", None, False, NOW)])
    fake = FakeLLM([step([call("find_people", name="Петя")]), step(answer="Ок")])
    await run_agent("кто такой Петя", tools, budgeted(fake), make_settings(), NOW)
    user = fake.requests[1].user
    assert "[S1] Петя · person_id 501" in user and "person_brief или search" in user
