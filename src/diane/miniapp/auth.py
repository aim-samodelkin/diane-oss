"""Проверка Telegram WebApp `initData`: подпись токеном бота, срок, user_id владельца.

https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app
Строка проверки — все поля, кроме `hash`, `key=value` по алфавиту через `\\n`.
Ключ — HMAC-SHA256 токена бота ключом "WebAppData". `initData` в лог и в текст
исключения не попадает: там имя и username владельца.
"""

import hashlib
import hmac
import json
import re
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qsl

# Часы телефона могут спешить: auth_date из будущего допускаем на столько.
CLOCK_SKEW = timedelta(seconds=60)
_HEX64 = re.compile(r"[0-9a-f]{64}")


class InitDataError(Exception):
    """Вход отклонён. `reason`: missing, malformed, bad_hash, expired, not_owner."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _secret(bot_token: str) -> bytes:
    return hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()


def check_init_data(
    init_data: str, bot_token: str, owner_id: int, now: datetime, max_age: timedelta
) -> int:
    """user_id из `initData`, если подпись верна, срок не вышел и это владелец."""
    if not init_data:
        raise InitDataError("missing")
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True)
    except ValueError:
        raise InitDataError("malformed") from None
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise InitDataError("malformed")
    received = fields.pop("hash", None)
    if received is None:
        raise InitDataError("missing")
    if not _HEX64.fullmatch(received):
        raise InitDataError("malformed")
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    expected = hmac.new(_secret(bot_token), check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received):
        raise InitDataError("bad_hash")
    try:
        auth = datetime.fromtimestamp(int(fields["auth_date"]), UTC)
        user = json.loads(fields["user"])
        user_id = user["id"]
    except (KeyError, ValueError, TypeError, OverflowError):
        raise InitDataError("malformed") from None
    if not isinstance(user_id, int) or isinstance(user_id, bool):
        raise InitDataError("malformed")
    if auth > now + CLOCK_SKEW or now - auth > max_age:
        raise InitDataError("expired")
    if user_id != owner_id:
        raise InitDataError("not_owner")
    return user_id
