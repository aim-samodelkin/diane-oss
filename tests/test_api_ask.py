"""POST /api/v1/app/ask: вопрос Дайане из Mini App через агентный цикл этапа 6."""

import json
import logging
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from apifakes import NOW, OWNER, TOKEN, auth_header, init_data
from fakes import FakeLLM, FakeSpendRepo, FakeToolBox, make_hit, make_settings
from fastapi import FastAPI

from diane.agent.tools import Tools
from diane.api.app import create_app
from diane.llm.budget import Budget, BudgetedLLM
from diane.llm.types import LLMError

MSK = ZoneInfo("Europe/Moscow")
URL = "/api/v1/app/ask"
FIELDS = ("query", "name", "kind", "person_id", "chat_id", "episode_id", "since", "until")
QUESTION = "Что решили с плиткой у Пети?"


def step(
    calls: list[dict[str, Any]] | None = None,
    answer: str | None = None,
    sources: list[str] | None = None,
) -> str:
    return json.dumps({"calls": calls or [], "answer": answer, "sources": sources or []})


def search(query: str) -> dict[str, Any]:
    return {"tool": "search", **{f: None for f in FIELDS}, "query": query}


def budgeted(fake: FakeLLM, spent: str | None = None) -> BudgetedLLM:
    spend = FakeSpendRepo(lambda: NOW)
    if spent is not None:
        spend.add_spent(NOW, spent)
    budget = Budget(spend, Decimal("0.3"), Decimal("10"), Decimal("0.05"), MSK, lambda: NOW)
    return BudgetedLLM(fake, budget, spend)


def make_app(tools: FakeToolBox, llm: BudgetedLLM) -> FastAPI:
    app = create_app(make_settings(telegram_bot_token=TOKEN, owner_telegram_id=OWNER))
    app.state.clock = lambda: NOW
    app.state.tools = tools
    app.state.agent_llm = llm
    return app


async def post(app: FastAPI, body: object, headers: dict[str, str] | None = None) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        return await c.post(URL, json=body, headers=auth_header() if headers is None else headers)


@pytest.mark.parametrize("headers", [{}, auth_header(init_data(uid=9))])
async def test_ask_needs_owner(headers: dict[str, str]) -> None:
    tools = FakeToolBox(hits=[make_hit()])
    fake = FakeLLM([])
    r = await post(make_app(tools, budgeted(fake)), {"question": QUESTION}, headers)
    assert r.status_code == 401 and r.json() == {"detail": "unauthorized"}
    assert tools.calls == [] and fake.calls == 0
    assert r.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "body", [{"question": ""}, {"question": "  \n "}, {"question": "я" * 1001}, {}, {"q": "x"}]
)
async def test_ask_rejects_bad_question(body: object) -> None:
    tools = FakeToolBox(hits=[make_hit()])
    fake = FakeLLM([])
    r = await post(make_app(tools, budgeted(fake)), body)
    assert r.status_code == 422
    assert tools.calls == [] and fake.calls == 0


async def test_ask_answer_with_numbered_sources() -> None:
    tools = FakeToolBox(
        hits=[
            make_hit(11, text="Привезу плитку в четверг", chat_kind="private", chat_title="Петя"),
            make_hit(12, text="Плитку решили брать серую"),
        ]
    )
    fake = FakeLLM(
        [
            step([search("плитка")]),
            step(answer="Серую [S2], везут в четверг [S1] и [S9].", sources=["S2", "S1"]),
        ]
    )
    r = await post(make_app(tools, budgeted(fake)), {"question": f"  {QUESTION} "})
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    d = r.json()
    assert d["answer"] == "Серую [1], везут в четверг [2] и."
    assert d["stop"] == "answer" and d["fallback"] is False
    assert d["sources"] == [
        {
            "n": 1,
            "chat_title": "Ремонт",
            "chat_kind": "supergroup",
            "at": "2026-10-05T11:00:00Z",
            "link": "https://t.me/c/123/45",
            "quote": "Плитку решили брать серую",
            "episode_id": 12,
        },
        {
            "n": 2,
            "chat_title": "Петя",
            "chat_kind": "private",
            "at": "2026-10-05T11:00:00Z",
            "link": None,
            "quote": "Привезу плитку в четверг",
            "episode_id": 11,
        },
    ]
    assert QUESTION in fake.requests[0].user


async def test_ask_fallback_on_budget_with_hits() -> None:
    long = "плитка " * 60
    hits = [make_hit(i, text=long if i == 1 else f"место {i}") for i in range(1, 8)]
    tools = FakeToolBox(hits=hits)
    fake = FakeLLM([])
    r = await post(make_app(tools, budgeted(fake, spent="1")), {"question": QUESTION})
    assert r.status_code == 200
    d = r.json()
    assert d["stop"] == "budget" and d["fallback"] is True
    assert d["answer"] == "Дневной лимит на модель исчерпан"
    assert [s["n"] for s in d["sources"]] == [1, 2, 3, 4, 5]
    assert [s["episode_id"] for s in d["sources"]] == [1, 2, 3, 4, 5]
    first = d["sources"][0]["quote"]
    assert len(first) <= 150 and first.endswith("…")
    assert d["sources"][1]["quote"] == "место 2"
    assert fake.calls == 0
    assert tools.calls == [("search", (QUESTION, None, None, None, None))]


async def test_ask_fallback_without_model() -> None:
    tools = FakeToolBox()
    r = await post(make_app(tools, budgeted(FakeLLM([LLMError("no_key")]))), {"question": "x"})
    d = r.json()
    assert r.status_code == 200
    assert d == {
        "answer": "Модель сейчас недоступна",
        "sources": [],
        "stop": "unavailable",
        "fallback": True,
    }


async def test_ask_logs_numbers_only(caplog: pytest.LogCaptureFixture) -> None:
    tools = FakeToolBox(hits=[make_hit(11, text="Привезу плитку в четверг")])
    fake = FakeLLM([step([search("плитка")]), step(answer="Секретный ответ [S1].")])
    with caplog.at_level(logging.DEBUG):
        r = await post(make_app(tools, budgeted(fake)), {"question": QUESTION})
    assert r.status_code == 200
    assert "вопрос из Mini App: шагов 2, источников 1, стоп answer, $0.0020" in caplog.text
    for secret in (QUESTION, "плитк", "Секретный", "четверг"):
        assert secret not in caplog.text


async def test_lifespan_builds_agent() -> None:
    app = create_app(make_settings(telegram_bot_token=TOKEN, owner_telegram_id=OWNER))
    async with app.router.lifespan_context(app):
        assert isinstance(app.state.tools, Tools)
        assert isinstance(app.state.agent_llm, BudgetedLLM)
