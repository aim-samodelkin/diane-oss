from diane.reader.tracking import classify
from diane.reader.types import ChatInfo, ChatKind, ChatMode

LIMIT = 50


def chat(
    kind: ChatKind,
    participants: int | None = None,
    is_bot: bool = False,
    is_self: bool = False,
) -> ChatInfo:
    return ChatInfo(
        id=100, kind=kind, title="Тест", participants=participants, is_bot=is_bot, is_self=is_self
    )


def test_private_is_full() -> None:
    assert classify(chat(ChatKind.PRIVATE), LIMIT) is ChatMode.FULL


def test_private_bot_is_off() -> None:
    assert classify(chat(ChatKind.PRIVATE, is_bot=True), LIMIT) is ChatMode.OFF


def test_saved_messages_is_off() -> None:
    assert classify(chat(ChatKind.PRIVATE, is_self=True), LIMIT) is ChatMode.OFF


def test_channel_is_off() -> None:
    assert classify(chat(ChatKind.CHANNEL, participants=10), LIMIT) is ChatMode.OFF


def test_small_group_is_mentions() -> None:
    assert classify(chat(ChatKind.GROUP, participants=12), LIMIT) is ChatMode.MENTIONS


def test_supergroup_at_limit_is_mentions() -> None:
    assert classify(chat(ChatKind.SUPERGROUP, participants=50), LIMIT) is ChatMode.MENTIONS


def test_supergroup_over_limit_is_off() -> None:
    assert classify(chat(ChatKind.SUPERGROUP, participants=51), LIMIT) is ChatMode.OFF


def test_group_unknown_size_is_off() -> None:
    assert classify(chat(ChatKind.GROUP, participants=None), LIMIT) is ChatMode.OFF


def test_excluded_service_chat_is_off() -> None:
    # 777000 — служебный чат «Telegram» (коды входа): личный, не бот, но не отслеживаем
    service_chat = ChatInfo(777000, ChatKind.PRIVATE, "Telegram", None, False, False)
    assert classify(service_chat, LIMIT, excluded={777000, 42777}) is ChatMode.OFF
    assert classify(chat(ChatKind.PRIVATE), LIMIT, excluded={777000}) is ChatMode.FULL
