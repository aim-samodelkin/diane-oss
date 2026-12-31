import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from apifakes import NOW, OWNER, TOKEN, FakeMiniApp, auth_header, init_data, make_detail
from botfakes import FakeItems, FakePeopleView
from fakes import make_item, make_settings
from fastapi import FastAPI
from test_screens import pview

from diane.api.app import create_app
from diane.items import ItemAction


def make_app(**kw: object) -> FastAPI:
    settings = make_settings(telegram_bot_token=TOKEN, owner_telegram_id=OWNER, **kw)
    app = create_app(settings)
    app.state.clock = lambda: NOW
    app.state.miniapp = FakeMiniApp([make_detail(make_item(5, "request_to_me"))])
    app.state.items = FakeItems([make_item(5, "request_to_me")])
    app.state.people = FakePeopleView([])
    return app


@pytest.fixture
def app() -> FastAPI:
    return make_app()


@pytest_asyncio.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield c


async def test_me_ok(client: httpx.AsyncClient) -> None:
    r = await client.get("/api/v1/app/me", headers=auth_header())
    assert r.status_code == 200
    assert r.json() == {"user_id": OWNER, "tz": "Europe/Moscow"}


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Bearer x"}, {"Authorization": "tma "}, auth_header(init_data(uid=9))],
)
async def test_me_rejected(client: httpx.AsyncClient, headers: dict[str, str]) -> None:
    r = await client.get("/api/v1/app/me", headers=headers)
    assert r.status_code == 401
    assert r.json() == {"detail": "unauthorized"}


async def test_no_bot_token_is_503() -> None:
    app = create_app(make_settings(owner_telegram_id=OWNER))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/v1/app/me", headers=auth_header())
    assert r.status_code == 503


async def test_no_owner_is_503() -> None:
    app = create_app(make_settings(telegram_bot_token=TOKEN))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/v1/app/me", headers=auth_header())
    assert r.status_code == 503


async def test_responses_not_cached(client: httpx.AsyncClient) -> None:
    ok = await client.get("/api/v1/app/me", headers=auth_header())
    bad = await client.get("/api/v1/app/me")
    assert ok.headers["cache-control"] == "no-store"
    assert bad.headers["cache-control"] == "no-store"


async def test_rejection_logged_without_init_data(
    client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    data = init_data(uid=9)
    with caplog.at_level(logging.INFO):
        await client.get("/api/v1/app/me", headers=auth_header(data))
    assert "not_owner" in caplog.text
    assert data not in caplog.text and "Алекс" not in caplog.text


async def test_item_detail_json(client: httpx.AsyncClient) -> None:
    r = await client.get("/api/v1/app/items/5", headers=auth_header())
    assert r.status_code == 200
    d = r.json()
    assert d["item"]["id"] == 5 and d["item"]["type"] == "request_to_me"
    assert d["episode"]["messages"][0]["text"] == "сообщение 1"
    assert d["episode"]["messages"][1]["outgoing"] is True
    assert d["source_message_id"] == 1 and d["link"] == "https://t.me/c/1/1"
    assert d["episode"]["importance_reason"] == "потому"


async def test_item_404(client: httpx.AsyncClient) -> None:
    r = await client.get("/api/v1/app/items/999", headers=auth_header())
    assert r.status_code == 404 and r.json() == {"detail": "not_found"}


async def test_api_401_does_not_touch_repo(app: FastAPI, client: httpx.AsyncClient) -> None:
    r = await client.get("/api/v1/app/items/5", headers=auth_header(init_data(uid=9)))
    assert r.status_code == 401
    assert app.state.miniapp.calls == []


async def test_messages_passes_params(app: FastAPI, client: httpx.AsyncClient) -> None:
    r = await client.get(
        "/api/v1/app/chats/-100/messages?anchor=5&direction=around&limit=20",
        headers=auth_header(),
    )
    assert r.status_code == 200 and len(r.json()) == 3
    assert app.state.miniapp.calls == [("messages", (-100, 5, "around", 20))]


async def test_messages_default_latest(app: FastAPI, client: httpx.AsyncClient) -> None:
    await client.get("/api/v1/app/chats/-100/messages", headers=auth_header())
    assert app.state.miniapp.calls == [("messages", (-100, None, "before", 30))]


@pytest.mark.parametrize("q", ["limit=0", "limit=101", "direction=up"])
async def test_messages_bad_params(client: httpx.AsyncClient, q: str) -> None:
    r = await client.get(f"/api/v1/app/chats/-100/messages?{q}", headers=auth_header())
    assert r.status_code == 422


async def test_action_done(app: FastAPI, client: httpx.AsyncClient) -> None:
    r = await client.post(
        "/api/v1/app/items/5/action", json={"action": "done"}, headers=auth_header()
    )
    assert r.status_code == 200
    body = r.json()
    assert body["changed"] is True and body["item"]["status"] == "done"
    assert app.state.items.applied == [(5, ItemAction.DONE, None)]


async def test_action_snooze(app: FastAPI, client: httpx.AsyncClient) -> None:
    r = await client.post(
        "/api/v1/app/items/5/action",
        json={"action": "snooze", "snooze_days": 3},
        headers=auth_header(),
    )
    assert r.status_code == 200
    assert app.state.items.applied == [(5, ItemAction.SNOOZE, 3)]


@pytest.mark.parametrize(
    "body",
    [{"action": "snooze", "snooze_days": 2}, {"action": "snooze"}, {"action": "boom"}],
)
async def test_action_bad_body(client: httpx.AsyncClient, body: dict[str, object]) -> None:
    r = await client.post("/api/v1/app/items/5/action", json=body, headers=auth_header())
    assert r.status_code == 422


async def test_action_missing_item(client: httpx.AsyncClient) -> None:
    r = await client.post(
        "/api/v1/app/items/999/action", json={"action": "done"}, headers=auth_header()
    )
    assert r.status_code == 404


@pytest_asyncio.fixture
async def static_client(tmp_path: Path) -> AsyncIterator[httpx.AsyncClient]:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<html>diane</html>")
    (tmp_path / "assets" / "a.js").write_text("console.log(1)")
    (tmp_path.parent / "secret.txt").write_text("nope")
    app = make_app(webapp_dist=tmp_path)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield c


async def test_app_serves_index(static_client: httpx.AsyncClient) -> None:
    r = await static_client.get("/app/")
    assert r.status_code == 200 and r.text == "<html>diane</html>"
    assert r.headers["content-type"].startswith("text/html")
    assert r.headers["cache-control"] == "no-cache"


async def test_app_redirects_without_slash(static_client: httpx.AsyncClient) -> None:
    r = await static_client.get("/app?item=5")
    assert r.status_code in (307, 308) and r.headers["location"] == "/app/?item=5"


async def test_app_spa_fallback(static_client: httpx.AsyncClient) -> None:
    r = await static_client.get("/app/items/5")
    assert r.status_code == 200 and r.text == "<html>diane</html>"


async def test_app_serves_assets(static_client: httpx.AsyncClient) -> None:
    r = await static_client.get("/app/assets/a.js")
    assert r.status_code == 200 and r.text == "console.log(1)"
    assert "immutable" in r.headers["cache-control"]


async def test_app_missing_asset_is_404(static_client: httpx.AsyncClient) -> None:
    r = await static_client.get("/app/assets/nope.js")
    assert r.status_code == 404


async def test_app_no_path_traversal(static_client: httpx.AsyncClient) -> None:
    r = await static_client.get("/app/..%2Fsecret.txt")
    assert "nope" not in r.text


async def test_app_without_dist_is_404(tmp_path: Path) -> None:
    app = make_app(webapp_dist=tmp_path / "missing")
    app.state.engine = None
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        assert (await c.get("/app/")).status_code == 404
        assert (await c.get("/api/v1/app/me", headers=auth_header())).status_code == 200


async def test_items_list_passes_tab(app: FastAPI, client: httpx.AsyncClient) -> None:
    r = await client.get("/api/v1/app/items?tab=wait&chat_id=-5&offset=30", headers=auth_header())
    assert r.status_code == 200
    assert r.json()["total"] == 1 and r.json()["items"][0]["id"] == 5
    assert app.state.miniapp.calls == [
        ("items", (["request_to_me", "question_to_me"], False, -5, 30, 30, None))
    ]


async def test_items_list_all_closed(app: FastAPI, client: httpx.AsyncClient) -> None:
    await client.get("/api/v1/app/items?tab=all&closed=true", headers=auth_header())
    assert app.state.miniapp.calls == [("items", (None, True, None, 0, 30, None))]


async def test_items_list_person_filter(app: FastAPI, client: httpx.AsyncClient) -> None:
    await client.get("/api/v1/app/items?person_id=10", headers=auth_header())
    assert app.state.miniapp.calls == [("items", (None, False, None, 0, 30, 10))]


async def test_items_counts_by_tab(app: FastAPI, client: httpx.AsyncClient) -> None:
    app.state.miniapp.counts = {
        "promise_mine": (3, 1, 0),
        "promise_theirs": (2, 0, 1),
        "request_to_me": (1, 1, 0),
        "question_to_me": (4, 0, 2),
        "decision": (5, 0, 0),
    }
    r = await client.get("/api/v1/app/items/counts?chat_id=-5", headers=auth_header())
    assert r.status_code == 200
    assert r.json() == {
        "mine": {"open": 3, "overdue": 1, "today": 0},
        "theirs": {"open": 2, "overdue": 0, "today": 1},
        "wait": {"open": 5, "overdue": 1, "today": 2},
        "all": {"open": 15, "overdue": 2, "today": 3},
    }
    # «сегодня» — в поясе Алекса; часы в тестах стоят на NOW
    ((name, args),) = app.state.miniapp.calls
    assert name == "open_counts" and args[:2] == (-5, None)


async def test_items_bad_tab_422(client: httpx.AsyncClient) -> None:
    r = await client.get("/api/v1/app/items?tab=nope", headers=auth_header())
    assert r.status_code == 422


async def test_chats_list(client: httpx.AsyncClient) -> None:
    r = await client.get("/api/v1/app/chats?query=Раб", headers=auth_header())
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 1 and body["chats"][0]["title"] == "Работа"


async def test_client_chat_flag_in_list_and_card(app: FastAPI, client: httpx.AsyncClient) -> None:
    from diane.views import ChatView

    app.state.items.chat_views[-5] = ChatView(-5, "group", "Работа", "full", 3, is_client=True)
    listed = await client.get("/api/v1/app/chats", headers=auth_header())
    card = await client.get("/api/v1/app/chats/-5", headers=auth_header())
    assert listed.json()["chats"][0]["is_client"] is True
    assert card.json()["is_client"] is True


async def test_chat_card_and_404(client: httpx.AsyncClient) -> None:
    ok = await client.get("/api/v1/app/chats/-5", headers=auth_header())
    assert ok.status_code == 200 and ok.json()["mode"] == "full"
    assert ok.json()["is_client"] is False
    missing = await client.get("/api/v1/app/chats/-6", headers=auth_header())
    assert missing.status_code == 404


async def test_chat_mode_set(app: FastAPI, client: httpx.AsyncClient) -> None:
    r = await client.post("/api/v1/app/chats/-5/mode", json={"mode": "off"}, headers=auth_header())
    assert r.status_code == 200 and r.json()["mode"] == "off"
    assert app.state.items.modes == [(-5, "off")]


async def test_chat_mode_private_mentions_422(app: FastAPI, client: httpx.AsyncClient) -> None:
    from diane.views import ChatView

    app.state.items.chat_views[7] = ChatView(7, "private", "Петя", "full", 1)
    r = await client.post(
        "/api/v1/app/chats/7/mode", json={"mode": "mentions"}, headers=auth_header()
    )
    assert r.status_code == 422


async def test_chat_mode_bad_value_422(client: httpx.AsyncClient) -> None:
    r = await client.post("/api/v1/app/chats/-5/mode", json={"mode": "x"}, headers=auth_header())
    assert r.status_code == 422


async def test_search_post(app: FastAPI, client: httpx.AsyncClient) -> None:
    r = await client.post(
        "/api/v1/app/search",
        json={"q": "  договор ", "chat_id": -5, "since": "2026-11-01", "until": "2026-11-14"},
        headers=auth_header(),
    )
    assert r.status_code == 200
    assert r.json() == {"hits": [], "total": 0}
    name, (q, chat_id, since, until, offset, limit, person_id) = app.state.miniapp.calls[-1]
    assert person_id is None
    assert name == "search" and q == "договор" and chat_id == -5
    # даты — по часовому поясу Алекса: начало 01.11 и начало 15.11 по Москве
    assert since == datetime(2026, 10, 31, 21, tzinfo=UTC)
    assert until == datetime(2026, 11, 14, 21, tzinfo=UTC)
    assert (offset, limit) == (0, 30)


async def test_search_get_not_allowed(client: httpx.AsyncClient) -> None:
    r = await client.get("/api/v1/app/search?q=договор", headers=auth_header())
    assert r.status_code == 405


@pytest.mark.parametrize("q", ["", "   ", "x" * 201])
async def test_search_bad_query_422(client: httpx.AsyncClient, q: str) -> None:
    r = await client.post("/api/v1/app/search", json={"q": q}, headers=auth_header())
    assert r.status_code == 422


async def test_search_not_logged(
    client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        await client.post("/api/v1/app/search", json={"q": "секретный"}, headers=auth_header())
    assert "секретный" not in caplog.text


async def test_reports_list(app: FastAPI, client: httpx.AsyncClient) -> None:
    r = await client.get("/api/v1/app/reports?offset=30", headers=auth_header())
    assert r.status_code == 200 and r.json() == {"reports": [], "total": 0}
    assert app.state.miniapp.calls == [("reports", (30, 30))]


async def test_report_404(client: httpx.AsyncClient) -> None:
    r = await client.get("/api/v1/app/reports/9", headers=auth_header())
    assert r.status_code == 404


async def test_people_list(app: FastAPI, client: httpx.AsyncClient) -> None:
    r = await client.get("/api/v1/app/people?query=ив", headers=auth_header())
    assert r.status_code == 200 and r.json()["people"][0]["name"] == "Иван"
    assert app.state.miniapp.calls[-1] == ("people", ("ив", NOW, 0, 30))


async def test_person_card(app: FastAPI, client: httpx.AsyncClient) -> None:
    r = await client.get("/api/v1/app/people/10", headers=auth_header())
    assert r.status_code == 200
    body = r.json()
    assert body["person"]["id"] == 10
    assert body["weeks"] == [{"week": "2026-11-09", "theirs": 2, "mine": 1}]
    assert body["items"][0]["id"] == 5
    names = [c[0] for c in app.state.miniapp.calls]
    assert names == ["person", "person_weeks", "items"]
    assert app.state.miniapp.calls[1][1][3] == 26  # полгода по неделям


async def test_person_card_stats_and_memory(app: FastAPI, client: httpx.AsyncClient) -> None:
    app.state.people = FakePeopleView(
        [pview(10, card_text="Кто: сосед", card_updated_at=NOW - timedelta(days=1))]
    )
    body = (await client.get("/api/v1/app/people/10", headers=auth_header())).json()
    assert body["stats"]["msgs_30d"] == 42 and body["stats"]["median_gap_days"] == 5.0
    assert body["stats"]["started_by_me"] == 0.4
    assert body["card"]["text"] == "Кто: сосед"
    assert body["card"]["updated_at"].startswith("2026-11-13")


async def test_person_card_without_stage5_data(app: FastAPI, client: httpx.AsyncClient) -> None:
    app.state.people = FakePeopleView([pview(10, stats=None)])
    body = (await client.get("/api/v1/app/people/10", headers=auth_header())).json()
    assert body["stats"] is None and body["card"] is None
    app.state.people = FakePeopleView([])  # человека нет в статистике этапа 5
    body = (await client.get("/api/v1/app/people/10", headers=auth_header())).json()
    assert body["stats"] is None and body["card"] is None and body["person"]["id"] == 10


async def test_search_person_filter(app: FastAPI, client: httpx.AsyncClient) -> None:
    await client.post(
        "/api/v1/app/search", json={"q": "смета", "person_id": 10}, headers=auth_header()
    )
    assert app.state.miniapp.calls[-1][1][-1] == 10


async def test_person_card_items_by_person(app: FastAPI, client: httpx.AsyncClient) -> None:
    """Открытые пункты с человеком: и личный чат, и где он участник."""
    await client.get("/api/v1/app/people/10", headers=auth_header())
    items = [c for c in app.state.miniapp.calls if c[0] == "items"]
    assert items == [("items", (None, False, None, 0, 50, 10))]


async def test_person_label_set(app: FastAPI, client: httpx.AsyncClient) -> None:
    app.state.people = FakePeopleView([pview(10)])
    app.state.miniapp.label = "ignore"
    r = await client.post(
        "/api/v1/app/people/10/label", json={"label": "ignore"}, headers=auth_header()
    )
    assert r.status_code == 200 and r.json()["label"] == "ignore"
    assert app.state.people.labels == [(10, "ignore")]
    r = await client.post(
        "/api/v1/app/people/10/label", json={"label": None}, headers=auth_header()
    )
    assert r.status_code == 200 and app.state.people.labels[-1] == (10, None)


async def test_person_label_bad_and_missing(app: FastAPI, client: httpx.AsyncClient) -> None:
    app.state.people = FakePeopleView([pview(10)])
    bad = await client.post(
        "/api/v1/app/people/10/label", json={"label": "vip"}, headers=auth_header()
    )
    assert bad.status_code == 422
    missing = await client.post(
        "/api/v1/app/people/99/label", json={"label": "important"}, headers=auth_header()
    )
    assert missing.status_code == 404


async def test_chat_card_memory(app: FastAPI, client: httpx.AsyncClient) -> None:
    people = FakePeopleView([])
    people.cards[("chat", -5)] = ("Чат про ремонт офиса", NOW - timedelta(days=2))
    app.state.people = people
    body = (await client.get("/api/v1/app/chats/-5", headers=auth_header())).json()
    assert body["title"] == "Работа" and body["memory"]["text"] == "Чат про ремонт офиса"
    app.state.people = FakePeopleView([])
    body = (await client.get("/api/v1/app/chats/-5", headers=auth_header())).json()
    assert body["memory"] is None


async def test_person_404(client: httpx.AsyncClient) -> None:
    r = await client.get("/api/v1/app/people/99", headers=auth_header())
    assert r.status_code == 404


async def test_every_app_route_requires_init_data(app: FastAPI, client: httpx.AsyncClient) -> None:
    from fastapi.routing import APIRoute

    from diane.api.miniapp import router

    routes = [r for r in router.routes if isinstance(r, APIRoute)]
    assert len(routes) >= 10
    for r in routes:
        path = r.path.replace("{item_id}", "5").replace("{chat_id}", "-5")
        path = path.replace("{report_id}", "1").replace("{person_id}", "10")
        for method in r.methods:
            resp = await client.request(method, path, json={})
            assert resp.status_code == 401, (method, path)
    assert app.state.miniapp.calls == [] and app.state.items.applied == []


async def test_app_null_byte_is_404(static_client: httpx.AsyncClient) -> None:
    assert (await static_client.get("/app/%00")).status_code == 404


async def test_api_error_logs_type_only(app: FastAPI, caplog: pytest.LogCaptureFixture) -> None:
    class Boom(Exception):
        pass

    async def broken(item_id: int) -> None:
        raise Boom("секретный текст переписки")

    app.state.miniapp.item_detail = broken
    transport = httpx.ASGITransport(app=app)  # исключение не должно выйти из приложения
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        with caplog.at_level(logging.INFO):
            r = await c.get("/api/v1/app/items/5", headers=auth_header())
    assert r.status_code == 500 and r.json() == {"detail": "internal_error"}
    assert "Boom" in caplog.text and "секретный" not in caplog.text


def test_setup_logging_keeps_api_info(monkeypatch: pytest.MonkeyPatch) -> None:
    """uvicorn настраивает только свои логгеры: без этого INFO от diane.api (отказы
    входа, действия) теряются."""
    from diane.api.app import setup_logging
    from diane.logs import RedactTokens

    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", [])
    monkeypatch.setattr(root, "level", logging.WARNING)
    setup_logging(make_settings())
    assert logging.getLogger("diane.api").isEnabledFor(logging.INFO)
    assert root.handlers and all(
        any(isinstance(f, RedactTokens) for f in h.filters) for h in root.handlers
    )


def test_access_log_drops_query() -> None:
    """Имена из `?query=` не попадают в журнал доступа uvicorn."""
    from diane.api.app import DropQuery

    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "",
        0,
        '%s - "%s %s HTTP/%s" %d',
        ("1.2.3.4:5", "GET", "/api/v1/app/people?query=Иван", "1.1", 200),
        None,
    )
    assert DropQuery().filter(record)
    assert "Иван" not in record.getMessage() and "/api/v1/app/people" in record.getMessage()


async def test_person_card_trend_uses_weekly_thresholds(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    """«Общаетесь реже» — по тем же порогам, что «Стали реже» в недельной сводке."""
    from dataclasses import replace

    base = pview(10).stats
    assert base is not None
    cases = [
        (replace(base, msgs_30d=4, msgs_prev90=60), {"down": True, "msgs_30d": 4, "usual": 20}),
        (replace(base, msgs_30d=50, msgs_prev90=60), {"down": False, "msgs_30d": 50, "usual": 20}),
        (replace(base, msgs_30d=15, msgs_prev90=60), None),
        # обычно меньше WEEKLY_DROP_MIN_PREV (10) — не динамика
        (replace(base, msgs_30d=0, msgs_prev90=24), None),
    ]
    for stats, expected in cases:
        app.state.people = FakePeopleView([pview(10, stats=stats)])
        body = (await client.get("/api/v1/app/people/10", headers=auth_header())).json()
        assert body["trend"] == expected


async def test_person_label_missing_does_not_write(app: FastAPI, client: httpx.AsyncClient) -> None:
    people = FakePeopleView([pview(99)])
    app.state.people = people
    r = await client.post(
        "/api/v1/app/people/99/label", json={"label": "ignore"}, headers=auth_header()
    )
    assert r.status_code == 404 and people.labels == []


@pytest.mark.parametrize("tab", ["focus", "unanswered"])
async def test_priority_list(tab: str, app: FastAPI, client: httpx.AsyncClient) -> None:
    url = f"/api/v1/app/items?tab={tab}&offset=3&limit=5"
    r = await client.get(url, headers=auth_header())
    assert r.status_code == 200
    name, args = app.state.miniapp.calls[0]
    assert name == "priorities" and args[0] == tab and args[-2:] == (3, 5)
    assert (await client.get(url + "&closed=true", headers=auth_header())).status_code == 422


async def test_archive_filter(app: FastAPI, client: httpx.AsyncClient) -> None:
    url = "/api/v1/app/items?archived=true"
    assert (await client.get(url + "&tab=mine", headers=auth_header())).status_code == 200
    assert app.state.miniapp.calls[0][0] == "archive"
    for extra in ("&closed=true", "&tab=focus", "&tab=unanswered"):
        assert (await client.get(url + extra, headers=auth_header())).status_code == 422
