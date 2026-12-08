from datetime import datetime

from aiogram.methods import AnswerCallbackQuery, EditMessageText
from botfakes import NOW, STRANGER, FakeItems, callback_update
from fakes import make_item
from test_bot import _deps, _feed

from diane.bot.callbacks import AlertCb
from diane.items import ItemAction
from diane.views import SignalView


class FakeSignals:
    """Сигналы для бота: пункты берёт из FakeItems, чтобы видеть их новый статус."""

    def __init__(self, items: FakeItems, item_ids: list[int]) -> None:
        self.items = items
        self.item_ids = item_ids
        self.reaction: str | None = None
        self.reacted: list[str] = []

    async def view(self, alert_id: int) -> SignalView | None:
        if alert_id != 7:
            return None
        return SignalView(
            alert_id=7,
            chat_title="Петя",
            summary="сводка",
            reason="потому",
            end_at=NOW,
            items=[self.items.items[i] for i in self.item_ids],
            reaction=self.reaction,
        )

    async def react(
        self, alert_id: int, kind: str, now: datetime
    ) -> tuple[SignalView | None, bool]:
        if alert_id != 7:
            return None, False
        changed = self.reaction != kind
        if changed:
            self.reaction = kind
            self.reacted.append(kind)
        return await self.view(alert_id), changed


def _setup(item_ids: list[int] | None = None) -> tuple[FakeItems, FakeSignals, object]:
    items = FakeItems([make_item(5, "request_to_me"), make_item(6)])
    signals = FakeSignals(items, [5, 6] if item_ids is None else item_ids)
    deps = _deps(items)
    deps.signals = signals
    return items, signals, deps


def _answers(calls: list[object]) -> list[str | None]:
    return [c.text for c in calls if isinstance(c, AnswerCallbackQuery)]


def _edits(calls: list[object]) -> list[EditMessageText]:
    return [c for c in calls if isinstance(c, EditMessageText)]


async def test_signal_feedback_buttons() -> None:
    _, signals, deps = _setup()
    calls = await _feed(
        deps,  # type: ignore[arg-type]
        callback_update(AlertCb(a="down", id=7).pack()),
        callback_update(AlertCb(a="down", id=7).pack()),
        callback_update(AlertCb(a="up", id=7).pack()),
    )
    assert signals.reacted == ["not_important", "important"]
    assert _answers(calls) == ["Запомнила: такое не важно", "Уже отмечено", "Запомнила: важно"]
    edits = _edits(calls)
    assert edits and "⚡" in edits[0].text
    labels = [b.text for row in edits[0].reply_markup.inline_keyboard for b in row]  # type: ignore[union-attr]
    assert "• Не важно" in labels


async def test_signal_item_action_applies_to_main_item() -> None:
    items, _, deps = _setup()
    calls = await _feed(deps, callback_update(AlertCb(a="done", id=7).pack()))  # type: ignore[arg-type]
    assert items.applied == [(5, ItemAction.DONE, None)]
    assert _answers(calls) == ["Отметила: сделано"]
    assert "✓ Сделано" in _edits(calls)[0].text


async def test_signal_button_done_twice() -> None:
    items, _, deps = _setup()
    calls = await _feed(
        deps,  # type: ignore[arg-type]
        callback_update(AlertCb(a="done", id=7).pack()),
        callback_update(AlertCb(a="done", id=7).pack()),
    )
    assert _answers(calls) == ["Отметила: сделано", "Уже отмечено"]
    assert len(items.applied) == 2


async def test_signal_snooze_menu_back_and_snooze() -> None:
    items, _, deps = _setup()
    calls = await _feed(
        deps,  # type: ignore[arg-type]
        callback_update(AlertCb(a="snz", id=7).pack()),
        callback_update(AlertCb(a="back", id=7).pack()),
        callback_update(AlertCb(a="snooze", id=7, d=3).pack()),
        callback_update(AlertCb(a="snooze", id=7, d=5).pack()),  # не из меню — игнор
    )
    edits = _edits(calls)
    assert edits[0].text.endswith("Отложить на сколько?")
    assert "Отложить на сколько?" not in edits[1].text
    assert items.applied == [(5, ItemAction.SNOOZE, 3)]


async def test_signal_without_items_ignores_item_actions() -> None:
    items, _, deps = _setup(item_ids=[])
    calls = await _feed(deps, callback_update(AlertCb(a="done", id=7).pack()))  # type: ignore[arg-type]
    assert items.applied == []
    assert _answers(calls) == [None]


async def test_unknown_signal() -> None:
    _, _, deps = _setup()
    calls = await _feed(deps, callback_update(AlertCb(a="up", id=8).pack()))  # type: ignore[arg-type]
    assert _answers(calls) == ["Сигнал не найден"]
    assert _edits(calls) == []


async def test_stranger_signal_button_gets_no_reply() -> None:
    items, signals, deps = _setup()
    calls = await _feed(
        deps,  # type: ignore[arg-type]
        callback_update(AlertCb(a="down", id=7).pack(), uid=STRANGER),
        callback_update(AlertCb(a="done", id=7).pack(), uid=STRANGER),
    )
    assert calls == [] and signals.reacted == [] and items.applied == []
