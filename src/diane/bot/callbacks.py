"""Данные кнопок бота. Telegram ограничивает callback_data 64 байтами."""

from aiogram.filters.callback_data import CallbackData

from diane.views import Button


class ItemCb(CallbackData, prefix="i"):
    """Кнопка пункта. `a`: show, done, cancel, snz (меню «Отложить»), snooze (с `d` днями),
    wrong, undo, back (из меню «Отложить» обратно к карточке), draft («Подготовь ответ» и
    «Ещё вариант»), bad («Плохой черновик»).

    У `show` в `d` — id сообщения-карточки под списком (0 — карточки ещё нет).
    """

    a: str
    id: int
    d: int = 0


def item_button(n: int, item_id: int, card: int = 0) -> Button:
    """Кнопка-номер под итогом или списком: показывает пункт в карточке `card`."""
    return Button(str(n), ItemCb(a="show", id=item_id, d=card).pack())


class AlertCb(CallbackData, prefix="s"):
    """Кнопка сигнала `id`. `a`: done, cancel, snz, snooze (с `d` днями), wrong, undo, back —
    с главным пунктом сигнала; up / down — «Важно» / «Не важно»."""

    a: str
    id: int
    d: int = 0


class FwdCb(CallbackData, prefix="f"):
    """Кнопка под ответом на пересланное сообщение. Без id: исходное сообщение — то, на
    которое отвечает сообщение с кнопкой (`reply_to_message`). `a`: item (пункт), remind
    (меню «Напомнить»), rem (напомнить через `h` часов; `h=0` — завтра в 9), back (назад к
    меню), draft (черновик ответа), ctx (контекст)."""

    a: str
    h: int = 0


class ListCb(CallbackData, prefix="l"):
    """Список пунктов: вкладка `tab` (mine, theirs, wait), страница, карточка `c`."""

    tab: str
    page: int
    c: int = 0


class ChatCb(CallbackData, prefix="c"):
    """Чат: `a` — show, list, full, mentions, off. `page` — страница списка для «назад»."""

    a: str
    id: int
    page: int = 0


class PersonCb(CallbackData, prefix="p"):
    """Человек: `a` — show, list, important, ignore, clear, brief (справка). `page` —
    страница списка для «назад»."""

    a: str
    id: int
    page: int = 0


def link_card(data: str, card: int) -> str:
    """Та же кнопка, но ведёт в карточку `card`. Остальные кнопки не трогаем."""
    if data.startswith(f"{ItemCb.__prefix__}:"):
        cb = ItemCb.unpack(data)
        return cb.model_copy(update={"d": card}).pack() if cb.a == "show" else data
    if data.startswith(f"{ListCb.__prefix__}:"):
        return ListCb.unpack(data).model_copy(update={"c": card}).pack()
    return data
