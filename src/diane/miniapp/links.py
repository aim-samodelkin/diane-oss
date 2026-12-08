"""Ссылки в Telegram для «Открыть в Telegram».

На сообщение ссылка есть только у супергрупп и каналов: `t.me/c/<id>/<message_id>`,
где id — peer id без префикса -100. У личного чата — только сам чат по username,
у малой группы — ничего.
"""

_CHANNEL_PREFIX = -1_000_000_000_000


def message_link(
    kind: str, chat_id: int, message_id: int | None, username: str | None
) -> str | None:
    if kind in ("supergroup", "channel"):
        if chat_id > _CHANNEL_PREFIX:
            return None
        internal = -chat_id + _CHANNEL_PREFIX
        base = f"https://t.me/c/{internal}"
        return f"{base}/{message_id}" if message_id else base
    if kind == "private" and username:
        return f"https://t.me/{username}"
    return None
