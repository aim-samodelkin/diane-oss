"""Процесс reader: живое чтение Telegram от аккаунта владельца. Только чтение.

    python -m diane.reader

Порядок старта: подключение, get_me, подписка на живые события, список чатов. Потом в
фоне: догрузка того, что пришло за время простоя, размеры групп, загрузка истории.

Выход всегда с кодом 1 и после паузы, чтобы docker не перезапускал процесс каждую
секунду:
- нет сессии, она не читается, не авторизована или нет API_ID/HASH — лог «нужен вход:
  make tg-login», пауза 10 минут;
- FloodWait на старте (подключение, get_me, список чатов) пережидаем в том же процессе,
  до 5 попыток; после 5-й — пауза на срок FloodWait;
- другая ошибка (база, сеть) — в лог только тип, пауза 5 минут;
- клиент отключился — пауза 30 с.
"""

import asyncio
import logging
import struct
import sys
from collections.abc import AsyncIterator, Callable, Collection
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any, Protocol

from telethon.errors import FloodWaitError

from diane.config import Settings, get_settings
from diane.db import create_engine, create_session_factory
from diane.logs import install_redaction
from diane.notify import BotNotifier, Notifier, NullNotifier
from diane.reader.backfill import BackfillConfig, BackfillRepo, backfill_all, catch_up
from diane.reader.meta import MetaRepo, meta_backfill_all
from diane.reader.service import ReaderRepo, ReaderService
from diane.reader.telegram import (
    START_ATTEMPTS,
    FolderReadError,
    Sleep,
    TelethonHistory,
    build_client,
    client_folder_chat_ids,
    connect_with_floodwait,
    fill_group_sizes,
    list_chats,
    register_handlers,
    retry_floodwait,
    with_known_sizes,
)
from diane.reader.types import ChatMode, DialogInfo
from diane.storage.repo import Repo

log = logging.getLogger("diane.reader")

NEED_LOGIN_SLEEP = 600.0
RESTART_PAUSE = 300.0
DISCONNECT_PAUSE = 30.0


class ModesRepo(Protocol):
    async def modes_changed_since(self, t: datetime) -> dict[int, ChatMode]: ...

    async def beat(self, name: str, now: datetime) -> None: ...


class ClientFolderRepo(Protocol):
    async def sync_client_chats(self, chat_ids: set[int]) -> tuple[int, int]: ...


class StoreRepo(ReaderRepo, BackfillRepo, MetaRepo, ModesRepo, ClientFolderRepo, Protocol):
    """Всё, что reader берёт из базы: события, загрузка истории и счётчиков."""


RepoFactory = Callable[[Settings], AbstractAsyncContextManager[StoreRepo]]


@asynccontextmanager
async def open_repo(settings: Settings) -> AsyncIterator[StoreRepo]:
    engine = create_engine(settings.database_url.get_secret_value())
    try:
        yield Repo(create_session_factory(engine))
    finally:
        await engine.dispose()


async def _need_login(reason: str, sleep: Sleep = asyncio.sleep) -> int:
    log.error("нужен вход: make tg-login (%s)", reason)
    await sleep(NEED_LOGIN_SLEEP)
    return 1


async def load_chats(
    client: Any,
    service: ReaderService,
    repo: ReaderRepo,
    self_id: int,
    *,
    max_group_size: int,
    floodwait_margin: float,
    excluded: Collection[int] = frozenset(),
    sleep: Sleep = asyncio.sleep,
) -> list[DialogInfo]:
    """Шаг старта: список чатов и запись их в базу. Размеры групп здесь не запрашиваем.

    Размер группы берём из диалога или из базы (узнан раньше). Неизвестный — группа
    пока off. FloodWait от iter_dialogs — пережидаем и повторяем, до 5 попыток.
    """
    dialogs = await retry_floodwait(
        partial(list_chats, client, self_id, max_group_size, excluded),
        floodwait_margin,
        attempts=START_ATTEMPTS,
        sleep=sleep,
    )
    chats = with_known_sizes([d.chat for d in dialogs], await repo.known_chat_sizes())
    for chat in chats:
        await service.sync_chat(chat)
    return [replace(d, chat=c) for d, c in zip(dialogs, chats, strict=True)]


async def _run_backfill(
    client: Any,
    service: ReaderService,
    repo: StoreRepo,
    dialogs: list[DialogInfo],
    stored: dict[int, int],
    settings: Settings,
    self_id: int,
) -> None:
    """Догрузка пропущенного, размеры групп, загрузка истории, потом счётчики личных чатов.

    Ошибка здесь не должна убить живое чтение.
    """
    token = settings.telegram_bot_token
    notifier: Notifier = (
        BotNotifier(token.get_secret_value(), chat_id=self_id) if token else NullNotifier()
    )
    cfg = BackfillConfig(
        since=datetime.now(UTC) - timedelta(days=settings.backfill_days),
        batch_size=settings.backfill_batch_size,
        batch_pause=settings.backfill_batch_pause,
        chat_pause=settings.backfill_chat_pause,
        floodwait_margin=settings.floodwait_margin,
        notify_interval=settings.backfill_notify_interval,
    )
    source = TelethonHistory(client, self_id)
    try:
        # Сначала пропущенное за время простоя: это быстро и важнее истории.
        await catch_up(source, service, repo, dialogs, stored, cfg, asyncio.sleep)
        known = await repo.known_chat_sizes()
        chats = await fill_group_sizes(
            client,
            service,
            [d.chat for d in dialogs],
            known,
            floodwait_margin=settings.floodwait_margin,
            pause=settings.tracking_size_pause,
        )
        dialogs = [replace(d, chat=c) for d, c in zip(dialogs, chats, strict=True)]
        await backfill_all(source, service, repo, dialogs, cfg, notifier, asyncio.sleep)
        if settings.meta_backfill_enabled:
            # Тот же клиент и те же паузы: второй клиент на сессию не запускаем.
            meta_cfg = replace(
                cfg, since=datetime.now(UTC) - timedelta(days=settings.stats_history_days)
            )
            await meta_backfill_all(
                source,
                repo,
                dialogs,
                meta_cfg,
                notifier,
                asyncio.sleep,
                excluded=settings.tracking_excluded_ids,
            )
    except Exception as e:
        log.error("загрузка истории остановлена: %s", type(e).__name__)
    finally:
        if isinstance(notifier, BotNotifier):
            await notifier.aclose()


MODES_OVERLAP = timedelta(seconds=30)  # запас на расхождение часов процессов и базы


async def watch_loop(
    service: ReaderService,
    repo: ModesRepo,
    interval: float,
    sleep: Sleep = asyncio.sleep,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    is_connected: Callable[[], bool] = lambda: True,
) -> None:
    """Раз в `interval`: heartbeat (только пока клиент подключён — по нему worker узнаёт
    о простое) и режимы чатов, которые владелец переключил в боте.

    Ошибка одного прохода — в лог (только тип), цикл живёт.
    """
    since = clock()
    while True:
        now = clock()
        try:
            if is_connected():
                await repo.beat("reader", now)
        except Exception as e:
            log.warning("heartbeat: %s", type(e).__name__)
        await sleep(interval)
        now = clock()
        try:
            changed = await repo.modes_changed_since(since - MODES_OVERLAP)
            service.refresh_modes(changed)
            since = now
            if changed:
                log.info("режимы чатов обновлены: %s", len(changed))
        except Exception as e:
            log.warning("режимы чатов: %s", type(e).__name__)


async def client_folder_loop(
    client: Any,
    repo: ClientFolderRepo,
    settings: Settings,
    sleep: Sleep = asyncio.sleep,
) -> None:
    """Последовательно синхронизирует папку; сбой оставляет прежние метки до нового прохода."""
    while True:
        try:
            chat_ids = await client_folder_chat_ids(
                client,
                settings.client_chat_folder_name,
                margin=settings.floodwait_margin,
                sleep=sleep,
            )
            added, removed = await repo.sync_client_chats(chat_ids)
            log.info(
                "клиентские чаты: в папке=%s, добавлено=%s, снято=%s",
                len(chat_ids),
                added,
                removed,
            )
        except Exception as e:
            stage = f", шаг={e.stage}" if isinstance(e, FolderReadError) else ""
            log.warning("клиентские чаты: синхронизация: %s%s", type(e).__name__, stage)
        await sleep(settings.client_folder_sync_seconds)


def start_client_folder_sync(
    client: Any, repo: ClientFolderRepo, settings: Settings
) -> asyncio.Task[None]:
    return asyncio.create_task(client_folder_loop(client, repo, settings))


def start_background_tasks(
    client: Any,
    service: ReaderService,
    repo: StoreRepo,
    dialogs: list[DialogInfo],
    stored: dict[int, int],
    settings: Settings,
    self_id: int,
) -> list[asyncio.Task[None]]:
    """Фоновые задачи рядом с живым чтением: догрузка, размеры групп, загрузка истории."""
    return [
        asyncio.create_task(
            _run_backfill(client, service, repo, dialogs, stored, settings, self_id)
        )
    ]


def start_watch(
    client: Any, service: ReaderService, repo: ModesRepo, settings: Settings
) -> asyncio.Task[None]:
    """heartbeat и режимы чатов из бота — фоном, с первой секунды живого чтения."""
    return asyncio.create_task(
        watch_loop(
            service,
            repo,
            settings.health_beat_seconds,
            is_connected=lambda: bool(client.is_connected()),
        )
    )


async def _serve(client: Any, settings: Settings, repo_factory: RepoFactory, sleep: Sleep) -> float:
    """Старт и живое чтение до отключения. Возвращает паузу перед выходом, секунды."""
    await connect_with_floodwait(client, settings.floodwait_margin, sleep=sleep)
    if not await client.is_user_authorized():
        log.error("нужен вход: make tg-login (сессия не авторизована)")
        return NEED_LOGIN_SLEEP
    me = await retry_floodwait(client.get_me, settings.floodwait_margin, sleep=sleep)
    self_id = int(me.id)
    if self_id != settings.owner_telegram_id:
        log.error("аккаунт сессии не совпадает с OWNER_TELEGRAM_ID")
        return NEED_LOGIN_SLEEP
    client_folder_enabled = bool(settings.client_chat_folder_name.strip())
    async with repo_factory(settings) as repo:
        if not client_folder_enabled:
            await repo.sync_client_chats(set())
        service = ReaderService(
            repo,
            self_id,
            settings.tracking_max_group_size,
            excluded_ids=settings.tracking_excluded_ids,
        )
        # Граница догрузки — до подписки: что сохранят живые обработчики, её не сдвинет.
        stored = await repo.max_message_ids()
        # Живое чтение — сразу, до списка чатов: список на 4000 диалогов идёт минутами
        # (FloodWait), и всё, что пришло за это время, иначе потерялось бы.
        register_handlers(client, service, self_id, floodwait_margin=settings.floodwait_margin)
        # heartbeat — тоже сразу: пока грузится список чатов, reader уже читает
        tasks: list[asyncio.Task[None]] = [start_watch(client, service, repo, settings)]
        try:
            dialogs = await load_chats(
                client,
                service,
                repo,
                self_id,
                max_group_size=settings.tracking_max_group_size,
                floodwait_margin=settings.floodwait_margin,
                excluded=settings.tracking_excluded_ids,
                sleep=sleep,
            )
            if client_folder_enabled:
                tasks.append(start_client_folder_sync(client, repo, settings))
            tasks += start_background_tasks(
                client, service, repo, dialogs, stored, settings, self_id
            )
            log.info("reader запущен: аккаунт id=%s, диалогов %s", self_id, len(dialogs))
            await client.run_until_disconnected()
        finally:
            for task in tasks:
                task.cancel()
    log.warning("клиент отключился, ждём %.0f с и выходим", DISCONNECT_PAUSE)
    return DISCONNECT_PAUSE


async def run(
    settings: Settings,
    *,
    client_factory: Callable[[Settings], Any] = build_client,
    repo_factory: RepoFactory = open_repo,
    sleep: Sleep = asyncio.sleep,
) -> int:
    """Всегда возвращает 1 после паузы: docker перезапустит процесс, но не сразу.

    В лог идёт только тип ошибки: в тексте ошибок базы бывают параметры запроса,
    то есть тексты сообщений.
    """
    if settings.owner_telegram_id is None:
        log.error("нет OWNER_TELEGRAM_ID")
        await sleep(NEED_LOGIN_SLEEP)
        return 1
    if not settings.telegram_session_file.exists():
        return await _need_login("нет файла сессии", sleep)
    try:
        client = client_factory(settings)
    except RuntimeError:
        # build_client: нет TELEGRAM_API_ID или TELEGRAM_API_HASH
        return await _need_login("нет TELEGRAM_API_ID или TELEGRAM_API_HASH: make secrets", sleep)
    except (ValueError, struct.error, OSError) as e:
        return await _need_login(f"файл сессии не читается: {type(e).__name__}", sleep)
    except Exception as e:
        log.error("клиент не создан: %s, ждём %.0f с и выходим", type(e).__name__, RESTART_PAUSE)
        await sleep(RESTART_PAUSE)
        return 1

    try:
        pause = await _serve(client, settings, repo_factory, sleep)
    except FloodWaitError as e:
        # Шаг старта (подключение, get_me или список чатов) упёрся в FloodWait
        # 5 раз подряд. Без паузы docker сразу перезапустит процесс, и тот снова
        # упрётся в лимит.
        pause = int(e.seconds) * settings.floodwait_margin + 5
        log.warning(
            "FloodWait на старте (подключение, get_me или список чатов) %s раз подряд:"
            " %s с, ждём %.0f с и выходим",
            START_ATTEMPTS,
            e.seconds,
            pause,
        )
    except Exception as e:
        # База недоступна, сеть, ошибка в коде: без паузы docker перезапускал бы
        # процесс каждую секунду.
        pause = RESTART_PAUSE
        log.error("reader остановлен: %s, ждём %.0f с и выходим", type(e).__name__, pause)
    finally:
        try:
            await client.disconnect()
        except Exception as e:
            log.warning("отключение клиента: %s", type(e).__name__)
    await sleep(pause)
    return 1


def main() -> int:
    settings = get_settings()
    level = logging.getLevelNamesMapping().get(settings.log_level.upper(), logging.INFO)
    logging.basicConfig(
        level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stdout
    )
    install_redaction()  # токен бота стоит в адресе Bot API (уведомления о загрузке)
    # Отладочные логи Telethon подробны; выше INFO их не поднимаем.
    logging.getLogger("telethon").setLevel(max(level, logging.INFO))
    return asyncio.run(run(settings))


if __name__ == "__main__":
    sys.exit(main())
