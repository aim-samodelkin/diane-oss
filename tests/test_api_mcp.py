"""MCP-сервер Дайаны на /api/v1/agent/mcp: вход по токену агента, инструменты, логи."""

import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from typing import Any

import anyio
import httpx
import pytest
from apifakes import NOW, OWNER, TOKEN, FakeTokens, budgeted
from fakes import FakeLLM, FakeToolBox, make_hit, make_settings
from fastapi import FastAPI

from diane.api.app import create_app

URL = "/api/v1/agent/mcp"
HERMES = "dia_hermes-test-token-0123456789abcdefghijklmnop"
BEARER = {"Authorization": f"Bearer {HERMES}"}
MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "MCP-Protocol-Version": "2025-11-25",
}
QUESTION = "Что решили с плиткой у Пети?"
TOOLS = {"ask_diane", "search", "episode", "find_people", "person_brief", "open_items"}


def step(answer: str) -> str:
    return json.dumps({"calls": [], "answer": answer, "sources": []})


def make_app(tools: FakeToolBox, fake: FakeLLM | None = None, **kw: object) -> FastAPI:
    app = create_app(make_settings(telegram_bot_token=TOKEN, owner_telegram_id=OWNER, **kw))
    app.state.clock = lambda: NOW
    app.state.tools = tools
    app.state.agent_llm = budgeted(fake or FakeLLM([]))
    app.state.tokens = FakeTokens({HERMES: "hermes"})
    return app


class Client:
    def __init__(self, app: FastAPI) -> None:
        self.app = app
        self.n = 0

    async def post(self, body: object, headers: dict[str, str] | None = None) -> httpx.Response:
        transport = httpx.ASGITransport(app=self.app)
        h = {**MCP_HEADERS, **(BEARER if headers is None else headers)}
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            return await c.post(URL, json=body, headers=h)

    async def rpc(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self.n += 1
        body = {"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {}}
        r = await self.post(body)
        assert r.status_code == 200, r.text
        data: dict[str, Any] = r.json()
        return data

    async def call(self, tool: str, **arguments: object) -> dict[str, Any]:
        data = await self.rpc("tools/call", {"name": tool, "arguments": arguments})
        result: dict[str, Any] = data["result"]
        return result


@asynccontextmanager
async def started(app: FastAPI) -> AsyncIterator[Client]:
    """MCP запущен, как в lifespan. Не фикстура: task group anyio нельзя закрыть в другой
    задаче, а pytest-asyncio делает setup и teardown в разных."""
    async with app.state.mcp.session_manager.run():
        yield Client(app)


@pytest.fixture
def mcp_app() -> FastAPI:
    return make_app(FakeToolBox(hits=[make_hit(11, text="Плитку решили брать серую")]))


@pytest.mark.parametrize(
    "headers", [{}, {"Authorization": "Bearer dia_unknown"}, {"Authorization": f"Basic {HERMES}"}]
)
async def test_needs_token(mcp_app: FastAPI, headers: dict[str, str]) -> None:
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    async with started(mcp_app) as c:
        r = await c.post(body, headers)
    assert r.status_code == 401 and r.json() == {"detail": "unauthorized"}
    assert r.headers["www-authenticate"] == "Bearer"
    assert r.headers["cache-control"] == "no-store"
    assert mcp_app.state.tools.calls == [] and mcp_app.state.tokens.requests == []


async def test_initialize(mcp_app: FastAPI) -> None:
    params = {
        "protocolVersion": "2025-11-25",
        "capabilities": {},
        "clientInfo": {"name": "hermes", "version": "0"},
    }
    async with started(mcp_app) as c:
        data = await c.rpc("initialize", params)
    assert data["result"]["serverInfo"]["name"] == "diane"
    assert "ask_diane" in data["result"]["instructions"]


async def test_tools_list(mcp_app: FastAPI) -> None:
    async with started(mcp_app) as c:
        data = await c.rpc("tools/list")
    tools = {t["name"]: t for t in data["result"]["tools"]}
    assert set(tools) == TOOLS
    assert all(t["description"] for t in tools.values())
    assert tools["ask_diane"]["inputSchema"]["required"] == ["question"]


async def test_call_search(mcp_app: FastAPI) -> None:
    async with started(mcp_app) as c:
        res = await c.call("search", query=" плитка ", person_id=501, since="2026-10-01")
    assert res["isError"] is False
    hits = res["structuredContent"]["hits"]
    assert [h["episode_id"] for h in hits] == [11]
    assert hits[0]["link"] == "https://t.me/c/123/45"
    assert res["structuredContent"]["semantic"] is True
    assert mcp_app.state.tools.calls == [("search", ("плитка", 501, None, date(2026, 10, 1), None))]
    assert mcp_app.state.tokens.requests == [(1, "POST", URL, 200)]


async def test_call_search_blank(mcp_app: FastAPI) -> None:
    async with started(mcp_app) as c:
        res = await c.call("search", query="  ")
    assert res["isError"] is True and mcp_app.state.tools.calls == []


async def test_call_episode_not_found(mcp_app: FastAPI) -> None:
    async with started(mcp_app) as c:
        res = await c.call("episode", episode_id=7)
    assert res["isError"] is True
    assert "not_found" in res["content"][0]["text"]


async def test_call_open_items_and_people(mcp_app: FastAPI) -> None:
    async with started(mcp_app) as c:
        assert (await c.call("open_items", kind="wait", person_id=501))["isError"] is False
        assert (await c.call("find_people", name="Петя"))["isError"] is False
    assert mcp_app.state.tools.calls == [
        ("items", (501, None, "wait")),
        ("find_people", ("Петя",)),
    ]


async def test_ask_diane_and_hourly_limit() -> None:
    fake = FakeLLM([step("Серую."), step("Лишний ответ.")])
    app = make_app(FakeToolBox(), fake, agent_ask_per_hour=1)
    async with started(app) as c:
        first = await c.call("ask_diane", question=QUESTION)
        second = await c.call("ask_diane", question=QUESTION)
    assert first["isError"] is False
    assert first["structuredContent"]["answer"] == "Серую."
    assert first["structuredContent"]["fallback"] is False
    assert second["isError"] is True
    assert "ask_rate_limited" in second["content"][0]["text"]
    assert fake.calls == 1


async def test_ask_diane_rejects_long_question(mcp_app: FastAPI) -> None:
    async with started(mcp_app) as c:
        res = await c.call("ask_diane", question="я" * 1001)
    assert res["isError"] is True and mcp_app.state.tools.calls == []


async def test_rate_limit_per_minute() -> None:
    app = make_app(FakeToolBox(), agent_rate_per_minute=1)
    async with started(app) as c:
        await c.rpc("tools/list")
        r = await c.post({"jsonrpc": "2.0", "id": 9, "method": "tools/list", "params": {}})
    assert r.status_code == 429 and r.json() == {"detail": "rate_limited"}


async def test_tool_error_logs_type_only(caplog: pytest.LogCaptureFixture) -> None:
    tools = FakeToolBox()

    async def broken(*args: object) -> None:
        raise ValueError("секретный текст переписки")

    tools.search = broken  # type: ignore[method-assign]
    app = make_app(tools)
    async with started(app) as c:
        with caplog.at_level(logging.DEBUG):
            res = await c.call("search", query="Иван Секретов")
    assert res["isError"] is True
    assert "internal_error" in res["content"][0]["text"]
    assert "секретный" not in json.dumps(res, ensure_ascii=False)
    assert "mcp: search: ошибка ValueError" in caplog.text
    for secret in ("секретный", "Секретов", HERMES):
        assert secret not in caplog.text


async def test_question_and_answer_not_logged(caplog: pytest.LogCaptureFixture) -> None:
    fake = FakeLLM([step("Секретный ответ про четверг.")])
    app = make_app(FakeToolBox(hits=[make_hit(11, text="Привезу в четверг")]), fake)
    async with started(app) as c:
        with caplog.at_level(logging.DEBUG):
            res = await c.call("ask_diane", question=QUESTION)
            await c.call("search", query="Иван Секретов")
            bad = await c.call("search", query="Иван Секретов", person_id="Секретов")
    assert res["isError"] is False and bad["isError"] is True
    assert "mcp: hermes: ask_diane" in caplog.text
    for secret in (QUESTION, "плитк", "Секретный", "четверг", "Секретов", HERMES):
        assert secret not in caplog.text


async def test_lifespan_runs_mcp() -> None:
    app = create_app(make_settings(telegram_bot_token=TOKEN, owner_telegram_id=OWNER))
    async with app.router.lifespan_context(app):
        app.state.tokens = FakeTokens({HERMES: "hermes"})
        data = await Client(app).rpc("tools/list")
    assert {t["name"] for t in data["result"]["tools"]} == TOOLS


async def test_get_and_delete_not_allowed(mcp_app: FastAPI) -> None:
    async with started(mcp_app):
        transport = httpx.ASGITransport(app=mcp_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            for method in ("GET", "DELETE"):
                r = await c.request(method, URL, headers={**MCP_HEADERS, **BEARER})
                assert r.status_code == 405, method
    assert mcp_app.state.tools.calls == []


async def test_modern_protocol_sees_token(mcp_app: FastAPI) -> None:
    """Протокол 2026-07-28 идёт другим путём SDK: токен должен дойти до инструмента и там."""
    async with started(mcp_app) as c:
        meta = {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientInfo": {"name": "t", "version": "0"},
            "io.modelcontextprotocol/clientCapabilities": {},
        }
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "search", "arguments": {"query": "плитка"}, "_meta": meta},
        }
        headers = {
            **BEARER,
            "MCP-Protocol-Version": "2026-07-28",
            "Mcp-Method": "tools/call",
            "Mcp-Name": "search",
        }
        r = await c.post(body, headers)
    assert r.status_code == 200
    assert mcp_app.state.tools.calls[-1][0] == "search"


async def test_concurrent_tokens_see_their_own(caplog: pytest.LogCaptureFixture) -> None:
    other = "dia_other-test-token-0123456789abcdefghijklmnopq"
    app = make_app(FakeToolBox())
    app.state.tokens = FakeTokens({HERMES: "hermes", other: "other"})
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "find_people", "arguments": {"name": "x"}},
    }
    async with started(app) as c:
        with caplog.at_level(logging.INFO):
            async with anyio.create_task_group() as tg:
                for token in (HERMES, other, HERMES, other):
                    tg.start_soon(c.post, body, {"Authorization": f"Bearer {token}"})
    assert caplog.text.count("mcp: hermes: find_people") == 2
    assert caplog.text.count("mcp: other: find_people") == 2


async def test_rate_limited_logged_with_route(caplog: pytest.LogCaptureFixture) -> None:
    app = make_app(FakeToolBox(), agent_rate_per_minute=1)
    async with started(app) as c:
        with caplog.at_level(logging.INFO):
            await c.rpc("tools/list")
            r = await c.post({"jsonrpc": "2.0", "id": 9, "method": "tools/list", "params": {}})
    assert r.status_code == 429
    assert f"agent: hermes POST {URL} 429" in caplog.text
