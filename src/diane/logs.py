"""Фильтр логов: вырезает токен бота и токен агента из любой строки и трейсбека.

Токен стоит в адресе Bot API (`…/bot123:ABC/getUpdates`), а сторонние библиотеки
(aiogram, aiohttp) иногда пишут адрес в текст ошибки. Ставится на обработчики
корневого логгера после `logging.basicConfig`.
"""

import logging
import re

TOKEN = re.compile(r"bot\d+:[A-Za-z0-9_-]+")
MASK = "bot<token>"
# Токен агента (`dia_` + 43 символа): сейчас никуда не пишется, маска — на будущее.
AGENT_TOKEN = re.compile(r"dia_[A-Za-z0-9_-]{20,}")
AGENT_MASK = "dia_<token>"


def redact(text: str) -> str:
    return AGENT_TOKEN.sub(AGENT_MASK, TOKEN.sub(MASK, text))


class RedactTokens(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        clean = redact(message)
        if clean != message:
            record.msg, record.args = clean, None
        if record.exc_info:
            text = logging.Formatter().formatException(record.exc_info)
            record.exc_text = redact(text)
            record.exc_info = None
        elif record.exc_text:
            record.exc_text = redact(record.exc_text)
        return True


def install_redaction() -> None:
    """Фильтр на все обработчики корневого логгера (вызывать после basicConfig)."""
    for handler in logging.getLogger().handlers:
        if not any(isinstance(f, RedactTokens) for f in handler.filters):
            handler.addFilter(RedactTokens())
