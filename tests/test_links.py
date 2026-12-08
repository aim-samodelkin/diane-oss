from diane.search.links import message_link


def test_link_supergroup_only() -> None:
    assert message_link(-1001234567890, "supergroup", 42) == "https://t.me/c/1234567890/42"
    assert message_link(-1001234567890, "group", 42) is None
    assert message_link(-1001234567890, "channel", 42) is None
    assert message_link(500, "private", 42) is None
    # странный id без префикса -100 — ссылки нет
    assert message_link(-5, "supergroup", 42) is None
