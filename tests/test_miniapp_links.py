from diane.miniapp.links import message_link


def test_links_supergroup() -> None:
    assert message_link("supergroup", -1001234567890, 42, None) == "https://t.me/c/1234567890/42"


def test_links_supergroup_without_message() -> None:
    assert message_link("supergroup", -1001234567890, None, None) == "https://t.me/c/1234567890"


def test_links_private_with_username() -> None:
    assert message_link("private", 555, 42, "ivan") == "https://t.me/ivan"


def test_links_private_without_username() -> None:
    assert message_link("private", 555, 42, None) is None


def test_links_basic_group() -> None:
    assert message_link("group", -4001, 42, None) is None


def test_links_channel_like_id_check() -> None:
    # супергруппа без префикса -100 — не наш формат, ссылку не придумываем
    assert message_link("supergroup", -42, 1, None) is None
