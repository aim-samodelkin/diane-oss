"""Ссылка на сообщение в Telegram.

`t.me/c/{id}/{message_id}` работает только для супергрупп (и каналов, их мы не читаем):
у обычных групп и личных чатов публичной ссылки на сообщение нет.
"""

# id супергруппы в Telethon (marked peer id): -100XXXXXXXXXX → XXXXXXXXXX
_SUPERGROUP_OFFSET = 10**12


def message_link(chat_id: int, chat_kind: str, message_id: int) -> str | None:
    if chat_kind != "supergroup":
        return None
    internal = -chat_id - _SUPERGROUP_OFFSET
    if internal <= 0:
        return None
    return f"https://t.me/c/{internal}/{message_id}"
