"""Пункты: действия владельца (кнопки), переходы статусов, подписи типов."""

from datetime import date
from enum import StrEnum


class ItemAction(StrEnum):
    ARCHIVE = "archive"
    DONE = "done"
    CANCEL = "cancel"
    SNOOZE = "snooze"
    WRONG = "wrong"
    UNDO = "undo"


# На сколько дней можно отложить пункт: «Завтра», «3 дня», «Неделя».
SNOOZE_DAYS = (1, 3, 7)

TYPE_LABELS: dict[str, str] = {
    "promise_mine": "Я обещал",
    "promise_theirs": "Мне обещали",
    "request_to_me": "Просят меня",
    "question_to_me": "Вопрос мне",
    "decision": "Решение",
    "deadline": "Срок",
}

_ACTIVE = frozenset({"open", "snoozed"})
_CLOSED = frozenset({"done", "cancelled", "snoozed", "archived"})
_TARGET = {
    ItemAction.ARCHIVE: "archived",
    ItemAction.DONE: "done",
    ItemAction.CANCEL: "cancelled",
    ItemAction.SNOOZE: "snoozed",
    ItemAction.WRONG: "cancelled",
}


def next_status(status: str, action: ItemAction) -> str | None:
    """Новый статус пункта после нажатия. None — нажатие ничего не меняет.

    Закрыть или отложить можно открытый и отложенный пункт (отложенный — отложить
    заново). Вернуть — закрытый, архивный или отложенный.
    """
    if action is ItemAction.UNDO:
        return "open" if status in _CLOSED else None
    return _TARGET[action] if status in _ACTIVE else None


def due_phrase(due: date, today: date | None) -> str:
    """Срок для владельца: дата и подпись относительно сегодняшнего дня (по его часовому поясу).

    Фразу о сроке из сообщения (`items.due_text`, «завтра») не показываем: она отсчитана
    от даты сообщения, и для пункта из истории врёт. `today` None — только дата.
    """
    text = f"{due:%d.%m}"
    if today is None:
        return text
    days = (due - today).days
    if days < 0:
        return f"{text}, просрочен на {-days} дн."
    if days == 0:
        return f"{text}, сегодня"
    if days == 1:
        return f"{text}, завтра"
    if days < 7:
        return f"{text}, через {days} дн."
    return text
