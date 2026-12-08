import json
import logging

import httpx
import pytest

from diane.notify import BotNotifier, Delivery, NullNotifier

TOKEN = "123456:FAKE-token-for-tests"


async def test_bot_notifier_posts_send_message() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await BotNotifier(TOKEN, 42, client).send("готово 3 из 10")

    assert len(requests) == 1
    req = requests[0]
    assert req.method == "POST"
    assert req.url.host == "api.telegram.org"
    assert req.url.path == f"/bot{TOKEN}/sendMessage"
    assert json.loads(req.content) == {"chat_id": 42, "text": "готово 3 из 10"}


async def test_bot_notifier_swallows_network_errors(caplog: pytest.LogCaptureFixture) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    caplog.set_level(logging.DEBUG)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await BotNotifier(TOKEN, 42, client).send("x")

    assert "ConnectError" in caplog.text
    assert TOKEN not in caplog.text


async def test_bot_notifier_logs_http_error_without_token(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"ok": False, "description": "bot was blocked"})

    caplog.set_level(logging.DEBUG)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await BotNotifier(TOKEN, 42, client).send("x")

    assert "403" in caplog.text
    assert TOKEN not in caplog.text


async def test_successful_send_does_not_log_token(caplog: pytest.LogCaptureFixture) -> None:
    # httpx на уровне INFO пишет полный адрес запроса, а в нём токен
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True})

    caplog.set_level(logging.DEBUG)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await BotNotifier(TOKEN, 42, client).send("x")

    assert TOKEN not in caplog.text


def test_bot_notifier_repr_has_no_token() -> None:
    assert TOKEN not in repr(BotNotifier(TOKEN, 42, httpx.AsyncClient()))


async def test_null_notifier_does_nothing() -> None:
    await NullNotifier().send("x")


async def test_send_rich_posts_html_and_keyboard() -> None:
    from diane.views import Button

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 77}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        mid = await BotNotifier(TOKEN, 42, client).send_rich(
            "<b>Итог</b>", [[Button("1", "i:show:5:0"), Button("2", "i:show:6:0")]]
        )

    assert mid == 77
    body = json.loads(requests[0].content)
    assert body["chat_id"] == 42 and body["text"] == "<b>Итог</b>"
    assert body["parse_mode"] == "HTML"
    assert body["link_preview_options"] == {"is_disabled": True}
    assert body["reply_markup"] == {
        "inline_keyboard": [
            [
                {"text": "1", "callback_data": "i:show:5:0"},
                {"text": "2", "callback_data": "i:show:6:0"},
            ]
        ]
    }


async def test_send_rich_without_keyboard() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await BotNotifier(TOKEN, 42, client).send_rich("x")
    assert "reply_markup" not in json.loads(requests[0].content)


async def test_send_rich_error_logs_code_only(caplog: pytest.LogCaptureFixture) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"ok": False, "description": "секретный текст"})

    caplog.set_level(logging.DEBUG)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await BotNotifier(TOKEN, 42, client).send_rich("переписка") is None
    assert "400" in caplog.text
    assert TOKEN not in caplog.text and "переписка" not in caplog.text
    assert "секретный" not in caplog.text


async def test_send_rich_network_error_returns_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await BotNotifier(TOKEN, 42, client).send_rich("x") is None


async def test_send_rich_web_app_button() -> None:
    from diane.views import Button

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await BotNotifier(TOKEN, 42, client).send_rich(
            "x", [[Button("1", "i:show:5:0")], [Button("Открыть Дайану", web_app="https://d/app/")]]
        )
    rows = json.loads(requests[0].content)["reply_markup"]["inline_keyboard"]
    assert rows[1] == [{"text": "Открыть Дайану", "web_app": {"url": "https://d/app/"}}]


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (200, {"ok": True, "result": {"message_id": 9}}, Delivery(True, 9, False)),
        (200, {"ok": True}, Delivery(True, None, False)),  # дошло, но без message_id
        (400, {"ok": False}, Delivery(False, None, True)),  # Telegram не примет и потом
        (403, {"ok": False}, Delivery(False, None, True)),
        (429, {"ok": False}, Delivery(False, None, False)),  # подождать и повторить
        (502, {"ok": False}, Delivery(False, None, False)),
    ],
)
async def test_send_checked_tells_rejected_from_transient(
    status: int, body: dict[str, object], expected: Delivery
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await BotNotifier(TOKEN, 42, client).send_checked("x") == expected


async def test_send_checked_network_error_is_transient() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await BotNotifier(TOKEN, 42, client).send_checked("x") == Delivery(
            False, None, False
        )
