"""API агентов: вопрос Дайане (`POST /ask`) и поиск по словам и смыслу (`POST /search`)."""

import json
import logging
from datetime import date
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from apifakes import NOW, OWNER, TOKEN, FakeTokens, budgeted
from fakes import FakeLLM, FakeToolBox, make_hit, make_settings
from fastapi import FastAPI

from diane.api.app import create_app

MSK = ZoneInfo("Europe/Moscow")
HERMES = "dia_hermes-test-token-0123456789abcdefghijklmnop"
OTHER = "dia_other-test-token-0123456789abcdefghijklmnopq"
BEARER = {"Authorization": f"Bearer {HERMES}"}
QUESTION = "Что решили с плиткой у Пети?"
FIELDS = ("query", "name", "kind", "person_id", "chat_id", "episode_id", "since", "until")


def step(
    calls: list[dict[str, Any]] | None = None,
    answer: str | None = None,
    sources: list[str] | None = None,
) -> str:
    return json.dumps({"calls": calls or [], "answer": answer, "sources": sources or []})


def search_call(query: str) -> dict[str, Any]:
    return {"tool": "search", **{f: None for f in FIELDS}, "query": query}


def make_app(tools: FakeToolBox, fake: FakeLLM, spent: str | None = None, **kw: object) -> FastAPI:
    app = create_app(make_settings(telegram_bot_token=TOKEN, owner_telegram_id=OWNER, **kw))
    app.state.clock = lambda: NOW
    app.state.tools = tools
    app.state.agent_llm = budgeted(fake, spent)
    app.state.tokens = FakeTokens({HERMES: "hermes", OTHER: "other"})
    return app


async def post(
    app: FastAPI, url: str, body: object, headers: dict[str, str] | None = None
) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        return await c.post(url, json=body, headers=BEARER if headers is None else headers)


@pytest.mark.parametrize("url", ["/api/v1/agent/ask", "/api/v1/agent/search"])
@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer dia_unknown"}])
async def test_needs_token(url: str, headers: dict[str, str]) -> None:
    tools = FakeToolBox(hits=[make_hit()])
    fake = FakeLLM([])
    r = await post(make_app(tools, fake), url, {"question": QUESTION, "q": "x"}, headers)
    assert r.status_code == 401
    assert tools.calls == [] and fake.calls == 0


async def test_search_rejects_old_paging_fields() -> None:
    tools = FakeToolBox()
    body = {"q": "плитка", "offset": 0, "limit": 30}
    r = await post(make_app(tools, FakeLLM([])), "/api/v1/agent/search", body)
    assert r.status_code == 422 and tools.calls == []


async def test_ask_answer_with_sources() -> None:
    tools = FakeToolBox(hits=[make_hit(11, text="Привезу плитку в четверг")])
    fake = FakeLLM([step([search_call("плитка")]), step(answer="В четверг [S1].")])
    app = make_app(tools, fake)
    r = await post(app, "/api/v1/agent/ask", {"question": f" {QUESTION} "})
    assert r.status_code == 200
    d = r.json()
    assert d["answer"] == "В четверг [1]."
    assert d["stop"] == "answer" and d["fallback"] is False
    assert d["sources"][0]["n"] == 1
    assert d["sources"][0]["link"] == "https://t.me/c/123/45"
    assert QUESTION in fake.requests[0].user
    assert app.state.tokens.requests == [(1, "POST", "/api/v1/agent/ask", 200)]


async def test_ask_fallback_without_model() -> None:
    tools = FakeToolBox(hits=[make_hit(11)])
    r = await post(make_app(tools, FakeLLM([]), spent="1"), "/api/v1/agent/ask", {"question": "x"})
    d = r.json()
    assert r.status_code == 200
    assert d["stop"] == "budget" and d["fallback"] is True
    assert [s["episode_id"] for s in d["sources"]] == [11]


@pytest.mark.parametrize("body", [{"question": ""}, {"question": "я" * 1001}, {}])
async def test_ask_rejects_bad_question(body: object) -> None:
    tools = FakeToolBox()
    fake = FakeLLM([])
    r = await post(make_app(tools, fake), "/api/v1/agent/ask", body)
    assert r.status_code == 422
    assert tools.calls == [] and fake.calls == 0


async def test_ask_hourly_limit_per_token() -> None:
    tools = FakeToolBox()
    fake = FakeLLM([step(answer="Ничего не нашла."), step(answer="И тут ничего.")])
    app = make_app(tools, fake, agent_ask_per_hour=1)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        ok = await c.post("/api/v1/agent/ask", json={"question": "x"}, headers=BEARER)
        over = await c.post("/api/v1/agent/ask", json={"question": "y"}, headers=BEARER)
        other = {"Authorization": f"Bearer {OTHER}"}
        third = await c.post("/api/v1/agent/ask", json={"question": "z"}, headers=other)
        me = await c.get("/api/v1/agent/me", headers=BEARER)
    assert ok.status_code == 200
    assert over.status_code == 429 and over.json() == {"detail": "ask_rate_limited"}
    assert int(over.headers["retry-after"]) > 60
    assert third.status_code == 200
    assert me.status_code == 200  # общий лимит не тронут
    assert fake.calls == 2


async def test_ask_logs_numbers_only(caplog: pytest.LogCaptureFixture) -> None:
    tools = FakeToolBox(hits=[make_hit(11, text="Привезу плитку в четверг")])
    fake = FakeLLM([step([search_call("плитка")]), step(answer="Секретный ответ [S1].")])
    with caplog.at_level(logging.DEBUG):
        r = await post(make_app(tools, fake), "/api/v1/agent/ask", {"question": QUESTION})
    assert r.status_code == 200
    assert "вопрос агента hermes: шагов 2, источников 1, стоп answer" in caplog.text
    for secret in (QUESTION, "плитк", "Секретный", "четверг", HERMES):
        assert secret not in caplog.text


async def test_search_hybrid() -> None:
    tools = FakeToolBox(hits=[make_hit(11, text="Плитку решили брать серую")])
    body = {"q": " плитка ", "person_id": 501, "since": "2026-10-01", "until": "2026-10-31"}
    r = await post(make_app(tools, FakeLLM([])), "/api/v1/agent/search", body)
    assert r.status_code == 200
    d = r.json()
    assert d["semantic"] is True
    assert d["hits"] == [
        {
            "episode_id": 11,
            "chat_id": -1000000000123,
            "chat_title": "Ремонт",
            "chat_kind": "supergroup",
            "message_id": 45,
            "at": "2026-10-05T11:00:00Z",
            "text": "Плитку решили брать серую",
            "link": "https://t.me/c/123/45",
        }
    ]
    assert tools.calls == [("search", ("плитка", 501, None, date(2026, 10, 1), date(2026, 10, 31)))]


@pytest.mark.parametrize("body", [{"q": ""}, {"q": "  "}, {"q": "я" * 201}, {}])
async def test_search_rejects_bad_query(body: object) -> None:
    tools = FakeToolBox()
    r = await post(make_app(tools, FakeLLM([])), "/api/v1/agent/search", body)
    assert r.status_code == 422 and tools.calls == []


async def test_search_logs_count_only(caplog: pytest.LogCaptureFixture) -> None:
    tools = FakeToolBox(hits=[make_hit(11)])
    with caplog.at_level(logging.DEBUG):
        await post(make_app(tools, FakeLLM([])), "/api/v1/agent/search", {"q": "Иван Секретов"})
    assert "поиск агента: найдено 1, по смыслу да" in caplog.text
    assert "Секретов" not in caplog.text
