"""Загрузка истории: медленно, с возобновлением и уважением к FloodWait.

Два прохода после старта reader:
1. catch_up — у чатов, где история уже загружалась, догружает сообщения новее
   сохранённых: то, что пришло, пока reader стоял.
2. backfill_all — история назад до `since` у чатов, где загрузка не закончена.

Тексты сообщений и названия чатов не попадают ни в логи, ни в уведомления:
только идентификаторы, счётчики и типы ошибок.
"""

import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from diane.notify import Notifier
from diane.reader.service import ReaderService
from diane.reader.telegram import floodwait_wait
from diane.reader.types import (
    ChatInfo,
    ChatMode,
    DialogInfo,
    FloodWait,
    MessageInfo,
    PersonInfo,
)
from diane.storage.repo import BackfillState

log = logging.getLogger(__name__)

Sleep = Callable[[float], Awaitable[None]]
Clock = Callable[[], float]

# Сообщение «загрузка началась» шлём, только если в очереди не меньше стольких чатов.
# Маленькая очередь (обычный перезапуск) — только итог.
START_NOTIFY_MIN_CHATS = 20


class HistorySource(Protocol):
    async def fetch(
        self, chat: ChatInfo, offset_id: int, limit: int
    ) -> list[tuple[MessageInfo, PersonInfo | None]]:
        """Сообщения старше `offset_id` (0 — с самого нового), от новых к старым."""
        ...

    async def fetch_newer(
        self, chat: ChatInfo, min_id: int, limit: int
    ) -> list[tuple[MessageInfo, PersonInfo | None]]:
        """Сообщения новее `min_id`, от старых к новым."""
        ...


class BackfillRepo(Protocol):
    async def get_backfill_state(self, chat_id: int) -> BackfillState | None: ...

    async def save_backfill_state(
        self, chat_id: int, oldest_message_id: int | None, done: bool, added: int
    ) -> None: ...


@dataclass
class BackfillConfig:
    since: datetime
    batch_size: int
    batch_pause: float
    chat_pause: float
    floodwait_margin: float
    # Не чаще одного сообщения о прогрессе за столько секунд (итог — всегда).
    notify_interval: float = 1800.0


async def backfill_chat(
    source: HistorySource,
    service: ReaderService,
    repo: BackfillRepo,
    chat: ChatInfo,
    cfg: BackfillConfig,
    sleep: Sleep,
) -> int:
    """Загружает историю одного чата с места остановки. Возвращает число новых сообщений."""
    state = await repo.get_backfill_state(chat.id)
    offset = (state.oldest_message_id if state else None) or 0
    total = 0
    while True:
        try:
            batch = await source.fetch(chat, offset, cfg.batch_size)
        except FloodWait as e:
            await floodwait_wait(e.seconds, cfg.floodwait_margin, sleep)
            continue
        if not batch:
            await repo.save_backfill_state(chat.id, offset or None, True, 0)
            break
        fresh = [(m, p) for m, p in batch if m.date >= cfg.since]
        reached_since = len(fresh) < len(batch)
        added = 0
        for m, p in fresh:
            if await service.on_new_message(chat, p, m):
                added += 1
        total += added
        offset = min(m.message_id for m, _ in batch)
        await repo.save_backfill_state(chat.id, offset, reached_since, added)
        log.info("история: chat_id=%s пачка=%s новых=%s", chat.id, len(batch), added)
        if reached_since:
            break
        await sleep(cfg.batch_pause)
    return total


async def _catch_up_chat(
    source: HistorySource,
    service: ReaderService,
    chat: ChatInfo,
    min_id: int,
    top: int,
    cfg: BackfillConfig,
    sleep: Sleep,
) -> int:
    """Сообщения чата новее `min_id` до `top` включительно. Возвращает число новых."""
    added = 0
    while True:
        try:
            batch = await source.fetch_newer(chat, min_id, cfg.batch_size)
        except FloodWait as e:
            await floodwait_wait(e.seconds, cfg.floodwait_margin, sleep)
            continue
        if not batch:
            return added
        for m, p in batch:
            if await service.on_new_message(chat, p, m):
                added += 1
        min_id = max(m.message_id for m, _ in batch)
        if min_id >= top:
            # дальше — то, что пришло после списка чатов: это ловят живые обработчики
            return added
        await sleep(cfg.batch_pause)


async def catch_up(
    source: HistorySource,
    service: ReaderService,
    repo: BackfillRepo,
    dialogs: list[DialogInfo],
    stored: dict[int, int],
    cfg: BackfillConfig,
    sleep: Sleep,
) -> int:
    """Догружает то, что пришло, пока reader стоял. Возвращает число новых сообщений.

    `stored` — самый большой message_id по чатам, снятый ДО подписки на живые события:
    сообщения, которые живой обработчик сохранит позже, границу не сдвигают.

    Берём только чаты, где история уже загружалась (есть состояние загрузки), и только
    если последнее сообщение диалога новее сохранённого. Чаты без состояния целиком
    грузит backfill_all. Чат загружен (done), но в базе от него ничего нет, а последнее
    сообщение моложе `since` — снимаем отметку done, и его загрузит backfill_all.
    """
    total = fetched = 0
    for d in dialogs:
        chat = d.chat
        if d.top_message_id is None:
            continue
        mode = await service.known_mode(chat.id)
        if mode is None or mode is ChatMode.OFF:
            continue
        state = await repo.get_backfill_state(chat.id)
        if state is None:
            continue
        min_id = stored.get(chat.id)
        if min_id is None:
            if state.done and d.last_date is not None and d.last_date >= cfg.since:
                await repo.save_backfill_state(chat.id, None, False, 0)
                log.info("догрузка: chat_id=%s отдан загрузке истории", chat.id)
            continue
        if d.top_message_id <= min_id:
            continue
        if fetched:
            await sleep(cfg.chat_pause)
        fetched += 1
        try:
            added = await _catch_up_chat(
                source, service, chat, min_id, d.top_message_id, cfg, sleep
            )
        except Exception as e:
            log.warning("догрузка: chat_id=%s ошибка %s", chat.id, type(e).__name__)
            continue
        total += added
        log.info("догрузка: chat_id=%s после message_id=%s новых=%s", chat.id, min_id, added)
    log.info("догрузка после перезапуска: чатов %s, сообщений %s", fetched, total)
    return total


async def backfill_all(
    source: HistorySource,
    service: ReaderService,
    repo: BackfillRepo,
    dialogs: list[DialogInfo],
    cfg: BackfillConfig,
    notify: Notifier,
    sleep: Sleep,
    clock: Clock = time.monotonic,
) -> None:
    """Грузит историю чатов по очереди. Выключенные и уже загруженные пропускает.

    Чат без состояния, где последнее сообщение старше `since`, сразу отмечает готовым.

    Уведомления владельцу: старт (если очередь большая), прогресс не чаще раза в
    `cfg.notify_interval` секунд и итог с числом ошибок. Про каждый сбой — только в лог.
    Маленькая очередь без новых сообщений и без ошибок — без уведомлений.
    """
    todo: list[ChatInfo] = []
    quiet = 0
    for d in dialogs:
        chat = d.chat
        if await service.known_mode(chat.id) is ChatMode.OFF:
            continue
        state = await repo.get_backfill_state(chat.id)
        if state is not None and state.done:
            continue
        if state is None and d.last_date is not None and d.last_date < cfg.since:
            # В окне чат молчал: грузить нечего, в Telegram не ходим.
            await repo.save_backfill_state(chat.id, None, True, 0)
            quiet += 1
            continue
        todo.append(chat)
    if quiet:
        log.info("история: без сообщений в окне, отмечено готовыми без запросов: %s", quiet)
    if not todo:
        return
    if len(todo) >= START_NOTIFY_MIN_CHATS:
        await notify.send(f"Загрузка истории: чатов {len(todo)}")
    messages = finished = errors = 0
    last_notify = clock()
    for i, chat in enumerate(todo):
        if i:
            await sleep(cfg.chat_pause)
        try:
            messages += await backfill_chat(source, service, repo, chat, cfg, sleep)
            finished += 1
        except Exception as e:
            log.warning("история: chat_id=%s ошибка %s", chat.id, type(e).__name__)
            errors += 1
        now = clock()
        if i + 1 < len(todo) and now - last_notify >= cfg.notify_interval:
            last_notify = now
            await notify.send(
                f"Загрузка истории: готово {finished} из {len(todo)}, сообщений {messages}"
            )
    log.info(
        "история закончена: чатов %s из %s, сообщений %s, ошибок %s",
        finished,
        len(todo),
        messages,
        errors,
    )
    if len(todo) < START_NOTIFY_MIN_CHATS and not messages and not errors:
        return  # обычный перезапуск без новостей: владельцу не пишем
    await notify.send(
        f"Загрузка истории закончена: чатов {finished} из {len(todo)}, сообщений {messages},"
        f" ошибок {errors}"
    )
