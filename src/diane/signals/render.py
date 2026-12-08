"""Вёрстка сигнала для отправки из worker: та же карточка, что у бота при нажатиях."""

from datetime import datetime
from zoneinfo import ZoneInfo

from diane.bot.screens import signal_card
from diane.views import Keyboard, SignalView


def render_signal(
    v: SignalView, tz: ZoneInfo, now: datetime, webapp_url: str | None = None
) -> tuple[str, Keyboard]:
    screen = signal_card(v, tz, now.astimezone(tz).date(), webapp_url)
    return screen.text, screen.keyboard
