"""Процесс bot: aiogram, long polling. Отвечает только владельцу (`OWNER_TELEGRAM_ID`).

    python -m diane.bot

В Telegram ходит только как бот (Bot API), к аккаунту владельца доступа нет. В лог — id,
счётчики и тип ошибки. Токен стоит в адресе Bot API, поэтому логи aiogram и aiohttp
не ниже WARNING, а тексты исключений не пишем.
"""

import asyncio
import logging
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import BotCommand, MenuButtonDefault, MenuButtonWebApp, WebAppInfo

from diane.agent.tools import Tools
from diane.bot.access import OwnerOnly
from diane.bot.handlers import BotDeps, build_router, on_error
from diane.bot.screens import COMMANDS, Screen, reminder_screen, status_screen
from diane.config import Settings, get_settings
from diane.llm.budget import budgeted_llm
from diane.llm.client import make_client
from diane.logs import install_redaction
from diane.notify import BotNotifier, CheckedNotifier, RichNotifier
from diane.ops.health import OpsStore, monitor_step, watches_for
from diane.reports.build import ReportDeps
from diane.reports.template import TEMPLATE_FILE, load_template
from diane.search.embed import HttpEmbedder
from diane.storage.stores import Stores, open_stores
from diane.views import ItemView

log = logging.getLogger("diane.bot")

RESTART_PAUSE = 60.0
Sleep = Callable[[float], Awaitable[None]]
Clock = Callable[[], datetime]
StoresFactory = Callable[[Settings], AbstractAsyncContextManager[Stores]]
BotFactory = Callable[[str], Bot]


def _now() -> datetime:
    return datetime.now(UTC)


def make_bot(token: str) -> Bot:
    return Bot(
        token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML, link_preview_is_disabled=True),
    )


def make_dispatcher(deps: BotDeps, owner_id: int) -> Dispatcher:
    dp = Dispatcher()
    dp.update.outer_middleware(OwnerOnly(owner_id))
    dp.errors.register(on_error)
    dp.include_router(build_router(deps))
    return dp


@asynccontextmanager
async def bot_deps(settings: Settings, stores: Stores, clock: Clock) -> AsyncIterator[BotDeps]:
    client = make_client(settings)
    # embedder лежит — поиск только по словам (EmbedUnavailable ловит hybrid.search)
    embedder = HttpEmbedder(settings.embed_url)
    try:
        llm = budgeted_llm(settings, stores.processing, client, clock)
        template = load_template(settings.prompts_dir / TEMPLATE_FILE)
        report_deps = ReportDeps(stores.reports, llm, settings, template)
        tz = ZoneInfo(settings.timezone)

        async def status(now: datetime) -> Screen:
            data = await stores.ops.status(now, tz)
            return status_screen(
                data,
                now,
                tz,
                timedelta(minutes=settings.health_stale_minutes),
                settings.llm_daily_budget_usd,
                settings.llm_monthly_budget_usd,
                signal_limit=settings.signal_daily_limit if settings.signals_enabled else None,
            )

        yield BotDeps(
            items=stores.items,
            reports=stores.reports,
            report_deps=report_deps,
            tz=tz,
            clock=clock,
            status=status,
            people=stores.people,
            tools=Tools(stores.search, stores.agent, embedder, settings),
            llm=llm,
            settings=settings,
            drafts=stores.agent,
            forwards=stores.agent,
            signals=stores.alerts,
            webapp_url=settings.webapp_url,
        )
    finally:
        await embedder.aclose()
        if client is not None:
            await client.aclose()


class ReminderStore(Protocol):
    async def due_reminders(self, now: datetime) -> list[ItemView]: ...

    async def mark_reminded(self, item_id: int, now: datetime, seen: datetime | None) -> None: ...


REMIND_MAX_FAILS = 3  # столько кругов подряд пункт может падать, потом его помечаем


async def send_reminders(
    store: ReminderStore,
    sender: CheckedNotifier,
    tz: ZoneInfo,
    now: datetime,
    webapp_url: str | None = None,
    failures: dict[int, int] | None = None,
) -> int:
    """Напоминания, время которых пришло: карточка пункта с кнопками. Telegram не принял
    из-за сети или 5xx — повтор на следующем круге; отказал насовсем (4xx) — больше не шлём.
    Неожиданная ошибка на пункте не мешает остальным; после `REMIND_MAX_FAILS` кругов
    подряд пункт помечается отправленным (`failures` живёт между кругами).
    Возвращает, сколько отправлено. В лог — только id пунктов и тип ошибки."""
    failures = {} if failures is None else failures
    sent = 0
    today = now.astimezone(tz).date()
    for v in await store.due_reminders(now):
        try:
            screen = reminder_screen(v, tz, today, webapp_url)
            d = await sender.send_checked(screen.text, screen.keyboard)
            if d.sent:
                sent += 1
            elif d.rejected:
                log.warning("напоминание: пункт %s, Telegram отказал, больше не шлю", v.id)
            else:
                log.warning("напоминание: пункт %s не отправлено, повторю", v.id)
                continue
            await store.mark_reminded(v.id, now, v.remind_at)
            failures.pop(v.id, None)
        except Exception as e:
            n = failures.get(v.id, 0) + 1
            failures[v.id] = n
            log.error("напоминание: пункт %s, ошибка %s, круг %d", v.id, type(e).__name__, n)
            if n >= REMIND_MAX_FAILS:
                try:
                    await store.mark_reminded(v.id, now, v.remind_at)
                    failures.pop(v.id, None)
                    log.error("напоминание: пункт %s пропущен после %d ошибок", v.id, n)
                except Exception as e2:
                    log.error("напоминание: пункт %s не помечен: %s", v.id, type(e2).__name__)
    if sent:
        log.info("напоминаний отправлено: %d", sent)
    return sent


async def watch_loop(
    ops: OpsStore,
    notifier: RichNotifier,
    settings: Settings,
    clock: Clock = _now,
    sleep: Sleep = asyncio.sleep,
    reminders: ReminderStore | None = None,
    sender: CheckedNotifier | None = None,
) -> None:
    """heartbeat бота, присмотр за worker и напоминания, раз в `health_beat_seconds`.
    Ошибки — тип в лог."""
    watches = watches_for("bot", settings)
    tz = ZoneInfo(settings.timezone)
    failures: dict[int, int] = {}
    while True:
        now = clock()
        try:
            await ops.beat("bot", now)
            await monitor_step(ops, notifier, watches, now, tz)
        except Exception as e:
            log.error("heartbeat и оповещения: %s", type(e).__name__)
        if reminders is not None and sender is not None:
            try:
                await send_reminders(reminders, sender, tz, now, settings.webapp_url, failures)
            except Exception as e:
                log.error("напоминания: %s", type(e).__name__)
        await sleep(settings.health_beat_seconds)


async def setup_bot(bot: Bot, owner_id: int, webapp_url: str | None) -> None:
    """Команды и кнопка меню «Дайана» (Mini App). Кнопку ставим только в чате владельца."""
    await bot.set_my_commands([BotCommand(command=c, description=d) for c, d in COMMANDS])
    # без WEBAPP_URL возвращаем обычную кнопку меню, иначе осталась бы старая
    button = (
        MenuButtonWebApp(text="Дайана", web_app=WebAppInfo(url=webapp_url))
        if webapp_url
        else MenuButtonDefault()
    )
    await bot.set_chat_menu_button(chat_id=owner_id, menu_button=button)


async def serve(bot: Bot, dp: Dispatcher, owner_id: int, webapp_url: str | None) -> None:
    await setup_bot(bot, owner_id, webapp_url)
    await bot.delete_webhook(drop_pending_updates=False)
    me = await bot.get_me()
    log.info("бот запущен: id=%s", me.id)
    await dp.start_polling(bot, allowed_updates=["message", "callback_query"], handle_signals=False)


async def run(
    settings: Settings,
    *,
    bot_factory: BotFactory = make_bot,
    stores_factory: StoresFactory = open_stores,
    clock: Clock = _now,
    sleep: Sleep = asyncio.sleep,
) -> int:
    """Возвращает 1 после паузы: docker перезапустит процесс, но не сразу."""
    token = settings.telegram_bot_token
    if token is None or not token.get_secret_value():
        log.error("нет TELEGRAM_BOT_TOKEN: make secrets")
        await sleep(RESTART_PAUSE)
        return 1
    if settings.owner_telegram_id is None:
        log.error("нет OWNER_TELEGRAM_ID: бот не знает, кому отвечать")
        await sleep(RESTART_PAUSE)
        return 1
    bot = bot_factory(token.get_secret_value())
    notifier = BotNotifier(token.get_secret_value(), settings.owner_telegram_id)
    try:
        async with stores_factory(settings) as stores, bot_deps(settings, stores, clock) as deps:
            watcher = asyncio.create_task(
                watch_loop(
                    stores.ops, notifier, settings, clock, reminders=stores.agent, sender=notifier
                )
            )
            try:
                dp = make_dispatcher(deps, settings.owner_telegram_id)
                await serve(bot, dp, settings.owner_telegram_id, settings.webapp_url)
            finally:
                watcher.cancel()
    except Exception as e:
        log.error("бот остановлен: %s", type(e).__name__)
    finally:
        await bot.session.close()
        await notifier.aclose()
    await sleep(RESTART_PAUSE)
    return 1


def setup_logging(settings: Settings) -> None:
    level = logging.getLevelNamesMapping().get(settings.log_level.upper(), logging.INFO)
    logging.basicConfig(
        level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stdout
    )
    install_redaction()
    # в адресе Bot API — токен; aiogram на INFO пишет каждый апдейт
    for name in ("aiogram", "aiohttp", "httpx", "httpcore"):
        logging.getLogger(name).setLevel(max(level, logging.WARNING))


def main() -> int:
    settings = get_settings()
    setup_logging(settings)
    return asyncio.run(run(settings))


if __name__ == "__main__":
    sys.exit(main())
