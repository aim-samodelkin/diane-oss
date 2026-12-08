"""Уведомления владельцу через бота Дайаны (Bot API).

Токен бота стоит в адресе запроса, поэтому адрес и текст исключений httpx в лог
не пишем — только тип ошибки или код ответа.
"""

import logging
from dataclasses import dataclass
from typing import Protocol

import httpx

from diane.views import Button, Keyboard

log = logging.getLogger(__name__)

# httpx на уровне INFO пишет в лог полный адрес запроса, а в нём токен бота.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


class Notifier(Protocol):
    async def send(self, text: str) -> None: ...


class NullNotifier:
    """Ничего не отправляет: бот не настроен или в тестах."""

    async def send(self, text: str) -> None:
        return None


class RichNotifier(Protocol):
    async def send_rich(self, text: str, keyboard: Keyboard | None = None) -> int | None: ...


@dataclass(frozen=True)
class Delivery:
    """Итог отправки. `sent` — Telegram принял (message_id может не прийти);
    `rejected` — Telegram ответил 4xx, кроме 429: этот текст не примет и потом.
    Ни то ни другое — сеть, 5xx или 429: повторить позже."""

    sent: bool
    message_id: int | None
    rejected: bool


class CheckedNotifier(Protocol):
    async def send_checked(self, text: str, keyboard: Keyboard | None = None) -> Delivery: ...


def _button(b: Button) -> dict[str, object]:
    if b.web_app:
        return {"text": b.text, "web_app": {"url": b.web_app}}
    return {"text": b.text, "callback_data": b.data}


class BotNotifier:
    """POST sendMessage. Ошибки сети и ответы не 2xx логирует и не бросает."""

    def __init__(self, token: str, chat_id: int, client: httpx.AsyncClient | None = None) -> None:
        self._url = f"https://api.telegram.org/bot{token}/sendMessage"
        self._chat_id = chat_id
        self._own_client = client is None
        self._client = client if client is not None else httpx.AsyncClient(timeout=10.0)

    def __repr__(self) -> str:
        return f"BotNotifier(chat_id={self._chat_id})"

    async def send(self, text: str) -> None:
        try:
            response = await self._client.post(
                self._url, json={"chat_id": self._chat_id, "text": text}
            )
        except httpx.HTTPError as e:
            log.warning("уведомление не отправлено: %s", type(e).__name__)
            return
        if not response.is_success:
            log.warning("уведомление не отправлено: HTTP %s", response.status_code)

    async def send_rich(self, text: str, keyboard: Keyboard | None = None) -> int | None:
        """HTML и кнопки. Возвращает message_id или None, если не отправилось."""
        return (await self.send_checked(text, keyboard)).message_id

    async def send_checked(self, text: str, keyboard: Keyboard | None = None) -> Delivery:
        """Как `send_rich`, но отличает «не примет никогда» от «повторить позже»."""
        body: dict[str, object] = {
            "chat_id": self._chat_id,
            "text": text,
            "parse_mode": "HTML",
            "link_preview_options": {"is_disabled": True},
        }
        if keyboard:
            body["reply_markup"] = {
                "inline_keyboard": [[_button(b) for b in row] for row in keyboard]
            }
        try:
            response = await self._client.post(self._url, json=body)
        except httpx.HTTPError as e:
            log.warning("сообщение не отправлено: %s", type(e).__name__)
            return Delivery(False, None, False)
        if not response.is_success:
            code = response.status_code
            log.warning("сообщение не отправлено: HTTP %s", code)
            return Delivery(False, None, 400 <= code < 500 and code != 429)
        try:
            return Delivery(True, int(response.json()["result"]["message_id"]), False)
        except (ValueError, KeyError, TypeError):
            log.warning("сообщение отправлено, но ответ без message_id")
            return Delivery(True, None, False)

    async def aclose(self) -> None:
        """Закрывает свой httpx-клиент; переданный снаружи не трогает."""
        if self._own_client:
            await self._client.aclose()
