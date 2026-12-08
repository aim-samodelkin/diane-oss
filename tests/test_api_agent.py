import logging
from collections.abc import AsyncIterator

import httpx
import pytest
import pytest_asyncio
from apifakes import NOW, OWNER, TOKEN, FakeMiniApp, FakeTokens, auth_header, make_detail
from botfakes import FakeItems, FakePeopleView
from fakes import FakeLLM, FakeToolBox, make_item, make_settings
from fastapi import FastAPI
from fastapi.routing import APIRoute

from diane.api import agent
from diane.api.app import create_app

HERMES = "dia_hermes-test-token-0123456789abcdefghijklmnop"
OTHER = "dia_other-test-token-0123456789abcdefghijklmnopq"
BEARER = {"Authorization": f"Bearer {HERMES}"}
# POST без записи: запрос в теле, а не в адресе
READ_POSTS = {"/api/v1/agent/search", "/api/v1/agent/ask"}


def make_app(**kw: object) -> FastAPI:
    settings = make_settings(telegram_bot_token=TOKEN, owner_telegram_id=OWNER, **kw)
    app = create_app(settings)
    app.state.clock = lambda: NOW
    app.state.miniapp = FakeMiniApp([make_detail(make_item(5, "request_to_me"))])
    app.state.items = FakeItems([make_item(5, "request_to_me")])
    app.state.people = FakePeopleView([])
    app.state.tokens = FakeTokens({HERMES: "hermes", OTHER: "other"})
    app.state.tools = FakeToolBox()
    app.state.agent_llm = FakeLLM([])
    return app


@pytest.fixture
def app() -> FastAPI:
    return make_app()


@pytest_asyncio.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield c


def agent_routes() -> list[APIRoute]:
    return [r for r in agent.router.routes if isinstance(r, APIRoute)]


def fill(path: str) -> str:
    for name, value in {
        "{item_id}": "5",
        "{chat_id}": "-5",
        "{report_id}": "1",
        "{person_id}": "10",
        "{episode_id}": "7",
    }.items():
        path = path.replace(name, value)
    return path


async def test_me(client: httpx.AsyncClient) -> None:
    r = await client.get("/api/v1/agent/me", headers=BEARER)
    assert r.status_code == 200
    assert r.json() == {"name": "hermes", "scope": "read"}


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer"},
        {"Authorization": "Bearer x"},
        {"Authorization": "Bearer dia_unknown"},
        {"Authorization": f"Basic {HERMES}"},
        {"Authorization": HERMES},
        auth_header(),  # initData Алекса — не токен агента
    ],
)
async def test_rejected(app: FastAPI, client: httpx.AsyncClient, headers: dict[str, str]) -> None:
    r = await client.get("/api/v1/agent/items", headers=headers)
    assert r.status_code == 401
    assert r.json() == {"detail": "unauthorized"}
    assert r.headers["www-authenticate"] == "Bearer"
    assert app.state.miniapp.calls == []


async def test_revoked_rejected(app: FastAPI, client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/v1/agent/me", headers=BEARER)).status_code == 200
    app.state.tokens.revoked.add("hermes")
    assert (await client.get("/api/v1/agent/me", headers=BEARER)).status_code == 401


async def test_token_in_query_not_accepted(client: httpx.AsyncClient) -> None:
    r = await client.get(f"/api/v1/agent/me?token={HERMES}")
    assert r.status_code == 401


async def test_bearer_does_not_open_miniapp(client: httpx.AsyncClient) -> None:
    r = await client.get("/api/v1/app/me", headers=BEARER)
    assert r.status_code == 401


async def test_every_agent_route_requires_token(app: FastAPI, client: httpx.AsyncClient) -> None:
    routes = agent_routes()
    assert len(routes) >= 12
    for r in routes:
        for method in r.methods:
            resp = await client.request(method, fill(r.path), json={"q": "x", "question": "x"})
            assert resp.status_code == 401, (method, r.path)
    assert app.state.miniapp.calls == [] and app.state.items.applied == []
    assert app.state.tools.calls == []


def test_agent_routes_read_only() -> None:
    for r in agent_routes():
        assert r.path.startswith("/api/v1/agent/"), r.path
        allowed = {"GET", "POST"} if r.path in READ_POSTS else {"GET"}
        assert r.methods <= allowed, (r.path, r.methods)


async def test_no_write_routes_under_agent(client: httpx.AsyncClient) -> None:
    for method, path, body in [
        ("POST", "/api/v1/agent/items/5/action", {"action": "done"}),
        ("POST", "/api/v1/agent/chats/-5/mode", {"mode": "off"}),
        ("POST", "/api/v1/agent/people/10/label", {"label": "important"}),
    ]:
        r = await client.request(method, path, json=body, headers=BEARER)
        assert r.status_code in (404, 405), path


async def test_items_same_as_miniapp(app: FastAPI, client: httpx.AsyncClient) -> None:
    a = await client.get("/api/v1/agent/items?tab=wait", headers=BEARER)
    m = await client.get("/api/v1/app/items?tab=wait", headers=auth_header())
    assert a.status_code == 200 and a.json() == m.json()
    assert a.json()["items"][0]["id"] == 5


async def test_item_detail_and_404(client: httpx.AsyncClient) -> None:
    ok = await client.get("/api/v1/agent/items/5", headers=BEARER)
    assert ok.status_code == 200 and ok.json()["episode"]["messages"][0]["text"] == "сообщение 1"
    missing = await client.get("/api/v1/agent/items/999", headers=BEARER)
    assert missing.status_code == 404 and missing.json() == {"detail": "not_found"}


async def test_episode_and_404(client: httpx.AsyncClient) -> None:
    ok = await client.get("/api/v1/agent/episodes/7", headers=BEARER)
    assert ok.status_code == 200
    body = ok.json()
    assert body["id"] == 7 and body["summary"] == "кратко" and len(body["messages"]) == 2
    assert (await client.get("/api/v1/agent/episodes/999", headers=BEARER)).status_code == 404


async def test_people_chats_reports(client: httpx.AsyncClient) -> None:
    people = await client.get("/api/v1/agent/people?query=Ив", headers=BEARER)
    assert people.status_code == 200 and people.json()["people"][0]["name"] == "Иван"
    card = await client.get("/api/v1/agent/people/10", headers=BEARER)
    assert card.status_code == 200 and card.json()["person"]["id"] == 10
    chats = await client.get("/api/v1/agent/chats", headers=BEARER)
    assert chats.status_code == 200 and chats.json()["total"] >= 1
    chat = await client.get("/api/v1/agent/chats/-5", headers=BEARER)
    assert chat.status_code == 200 and chat.json()["mode"] == "full"
    msgs = await client.get("/api/v1/agent/chats/-5/messages?limit=3", headers=BEARER)
    assert msgs.status_code == 200 and len(msgs.json()) == 3
    reports = await client.get("/api/v1/agent/reports", headers=BEARER)
    assert reports.status_code == 200 and reports.json() == {"reports": [], "total": 0}
    counts = await client.get("/api/v1/agent/items/counts", headers=BEARER)
    assert counts.status_code == 200 and set(counts.json()) == {"mine", "theirs", "wait", "all"}


async def test_search_post(app: FastAPI, client: httpx.AsyncClient) -> None:
    r = await client.post("/api/v1/agent/search", json={"q": " отчёт "}, headers=BEARER)
    assert r.status_code == 200 and r.json() == {"hits": [], "semantic": True}
    assert app.state.tools.calls == [("search", ("отчёт", None, None, None, None))]
    assert app.state.miniapp.calls == []


async def test_rate_limit_per_token() -> None:
    app = make_app(agent_rate_per_minute=2)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        assert (await c.get("/api/v1/agent/me", headers=BEARER)).status_code == 200
        assert (await c.get("/api/v1/agent/me", headers=BEARER)).status_code == 200
        r = await c.get("/api/v1/agent/me", headers=BEARER)
        assert r.status_code == 429 and r.json() == {"detail": "rate_limited"}
        assert int(r.headers["retry-after"]) >= 1
        other = {"Authorization": f"Bearer {OTHER}"}
        assert (await c.get("/api/v1/agent/me", headers=other)).status_code == 200
    assert (1, "GET", "/api/v1/agent/me", 429) not in app.state.tokens.requests


async def test_journal_has_route_template_only(app: FastAPI, client: httpx.AsyncClient) -> None:
    await client.get("/api/v1/agent/items/5", headers=BEARER)
    await client.post("/api/v1/agent/search", json={"q": "Иван Секретов"}, headers=BEARER)
    await client.get("/api/v1/agent/items/999", headers=BEARER)
    await client.get("/api/v1/agent/items")  # без токена — не в журнале
    assert app.state.tokens.requests == [
        (1, "GET", "/api/v1/agent/items/{item_id}", 200),
        (1, "POST", "/api/v1/agent/search", 200),
        (1, "GET", "/api/v1/agent/items/{item_id}", 404),
    ]


async def test_token_not_logged(
    client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        await client.post("/api/v1/agent/search", json={"q": "Иван Секретов"}, headers=BEARER)
        await client.get("/api/v1/agent/people?query=Петров", headers=BEARER)
        await client.get("/api/v1/agent/me", headers={"Authorization": "Bearer dia_wrong"})
    assert "hermes" in caplog.text  # имя токена — можно
    for secret in (HERMES, "dia_wrong", "Секретов", "Петров"):
        assert secret not in caplog.text


async def test_journal_failure_does_not_break_response(
    app: FastAPI, client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    async def broken(*args: object) -> None:
        raise RuntimeError("db down")

    app.state.tokens.log_request = broken
    with caplog.at_level(logging.INFO):
        r = await client.get("/api/v1/agent/me", headers=BEARER)
    assert r.status_code == 200
    assert "RuntimeError" in caplog.text


async def test_error_inside_is_500_and_journaled(
    app: FastAPI, caplog: pytest.LogCaptureFixture
) -> None:
    async def broken(item_id: int) -> None:
        raise ValueError("секретный текст переписки")

    app.state.miniapp.item_detail = broken
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        with caplog.at_level(logging.INFO):
            r = await c.get("/api/v1/agent/items/5", headers=BEARER)
    assert r.status_code == 500 and r.json() == {"detail": "internal_error"}
    assert "секретный" not in caplog.text
    assert app.state.tokens.requests == [(1, "GET", "/api/v1/agent/items/{item_id}", 500)]


async def test_no_store(client: httpx.AsyncClient) -> None:
    ok = await client.get("/api/v1/agent/me", headers=BEARER)
    bad = await client.get("/api/v1/agent/me")
    assert ok.headers["cache-control"] == "no-store"
    assert bad.headers["cache-control"] == "no-store"


async def test_openapi_agent_only(client: httpx.AsyncClient) -> None:
    r = await client.get("/api/v1/agent/openapi.json")
    assert r.status_code == 200
    spec = r.json()
    assert spec["paths"] and all(p.startswith("/api/v1/agent/") for p in spec["paths"])
    assert "/api/v1/agent/openapi.json" not in spec["paths"]
    schemes = spec["components"]["securitySchemes"]
    assert any(s["type"] == "http" and s["scheme"] == "bearer" for s in schemes.values())
    get_item = spec["paths"]["/api/v1/agent/items/{item_id}"]["get"]
    assert get_item["security"] and get_item["summary"]
    assert "post" not in spec["paths"]["/api/v1/agent/items/{item_id}"]


@pytest.mark.parametrize(
    "path",
    [
        "/items?tab=wait",
        "/items/counts",
        "/items/5",
        "/chats",
        "/chats/-5",
        "/chats/-5/messages?limit=3",
        "/people",
        "/people/10",
        "/reports",
    ],
)
async def test_reads_same_as_miniapp(client: httpx.AsyncClient, path: str) -> None:
    a = await client.get(f"/api/v1/agent{path}", headers=BEARER)
    m = await client.get(f"/api/v1/app{path}", headers=auth_header())
    assert a.status_code == m.status_code == 200
    assert a.json() == m.json()


async def test_miniapp_not_journaled(app: FastAPI, client: httpx.AsyncClient) -> None:
    await client.get("/api/v1/app/items", headers=auth_header())
    assert app.state.tokens.requests == []


async def test_rate_limited_not_written_to_journal() -> None:
    app = make_app(agent_rate_per_minute=1)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        for _ in range(5):
            await c.get("/api/v1/agent/me", headers=BEARER)
    assert app.state.tokens.requests == [(1, "GET", "/api/v1/agent/me", 200)]
