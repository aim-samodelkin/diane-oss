from diane.items import TYPE_LABELS, ItemAction, next_status


def test_next_status_from_open() -> None:
    assert next_status("open", ItemAction.DONE) == "done"
    assert next_status("open", ItemAction.CANCEL) == "cancelled"
    assert next_status("open", ItemAction.SNOOZE) == "snoozed"
    assert next_status("open", ItemAction.WRONG) == "cancelled"
    assert next_status("open", ItemAction.UNDO) is None


def test_next_status_from_closed() -> None:
    assert next_status("done", ItemAction.DONE) is None
    assert next_status("done", ItemAction.CANCEL) is None
    assert next_status("done", ItemAction.UNDO) == "open"
    assert next_status("cancelled", ItemAction.UNDO) == "open"


def test_snoozed_can_be_closed_and_undone() -> None:
    assert next_status("snoozed", ItemAction.DONE) == "done"
    assert next_status("snoozed", ItemAction.SNOOZE) == "snoozed"
    assert next_status("snoozed", ItemAction.UNDO) == "open"


def test_labels_for_all_types() -> None:
    assert set(TYPE_LABELS) == {
        "promise_mine",
        "promise_theirs",
        "request_to_me",
        "question_to_me",
        "decision",
        "deadline",
    }


def test_due_phrase_from_today() -> None:
    from datetime import date

    from diane.items import due_phrase

    today = date(2026, 11, 14)
    assert due_phrase(date(2026, 10, 21), today) == "21.10, просрочен на 24 дн."
    assert due_phrase(date(2026, 11, 13), today) == "13.11, просрочен на 1 дн."
    assert due_phrase(date(2026, 11, 14), today) == "14.11, сегодня"
    assert due_phrase(date(2026, 11, 15), today) == "15.11, завтра"
    assert due_phrase(date(2026, 11, 18), today) == "18.11, через 4 дн."
    assert due_phrase(date(2026, 12, 1), today) == "01.12"
