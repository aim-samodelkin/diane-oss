"""Счётчики личных чатов за 12 месяцев: дата и направление сообщений, без текста.

Нужны только статистике общения (contact_stats). Идут после загрузки истории тем же
клиентом и теми же паузами, возобновляются с места остановки. Текст сообщения из
пачки не читается и никуда не пишется; в лог и уведомления — только id и счётчики.
"""

import logging
import time
from collections.abc import Collection
from typing import Protocol

from diane.notify import Notifier
from diane.reader.backfill import (
    START_NOTIFY_MIN_CHATS,
    BackfillConfig,
    Clock,
    HistorySource,
    Sleep,
)
from diane.reader.telegram import floodwait_wait
from diane.reader.types import ChatInfo, ChatKind, ChatMode, DialogInfo, FloodWait, PersonInfo
from diane.storage.repo import BackfillState, MetaRow

log = logging.getLogger(__name__)

PREFIX = "Счётчики за 12 мес."


class MetaRepo(Protocol):
    async def save_meta(self, rows: list[MetaRow]) -> int: ...

    async def get_meta_state(self, chat_id: int) -> BackfillState | None: ...

    async def save_meta_state(
        self, chat_id: int, oldest_message_id: int | None, done: bool, added: int
    ) -> None: ...

    async def upsert_person(self, p: PersonInfo) -> None: ...

    async def get_chat_mode(self, chat_id: int) -> ChatMode | None: ...


def _wanted(chat: ChatInfo, excluded: Collection[int]) -> bool:
    return (
        chat.kind is ChatKind.PRIVATE
        and not chat.is_bot
        and not chat.is_self
        and chat.id not in excluded
    )


async def meta_backfill_chat(
    source: HistorySource,
    repo: MetaRepo,
    chat: ChatInfo,
    cfg: BackfillConfig,
    sleep: Sleep,
) -> int:
    """Счётчики одного чата с места остановки до `cfg.since`. Возвращает число новых."""
    state = await repo.get_meta_state(chat.id)
    offset = (state.oldest_message_id if state else None) or 0
    total = 0
    person_saved = False
    while True:
        try:
            batch = await source.fetch(chat, offset, cfg.batch_size)
        except FloodWait as e:
            await floodwait_wait(e.seconds, cfg.floodwait_margin, sleep)
            continue
        if not batch:
            await repo.save_meta_state(chat.id, offset or None, True, 0)
            break
        rows: list[MetaRow] = []
        for m, p in batch:
            if m.date < cfg.since:
                continue
            rows.append((chat.id, m.message_id, m.date, m.is_outgoing))
            if not person_saved and p is not None and p.id == chat.id:
                await repo.upsert_person(p)
                person_saved = True
        reached_since = len(rows) < len(batch)
        added = await repo.save_meta(rows)
        total += added
        offset = min(m.message_id for m, _ in batch)
        await repo.save_meta_state(chat.id, offset, reached_since, added)
        log.info("счётчики: chat_id=%s пачка=%s новых=%s", chat.id, len(batch), added)
        if reached_since:
            break
        await sleep(cfg.batch_pause)
    return total


async def meta_backfill_all(
    source: HistorySource,
    repo: MetaRepo,
    dialogs: list[DialogInfo],
    cfg: BackfillConfig,
    notify: Notifier,
    sleep: Sleep,
    clock: Clock = time.monotonic,
    excluded: Collection[int] = frozenset(),
) -> None:
    """Счётчики личных чатов по очереди: не боты, не «Избранное», не выключенные.

    Чат без состояния, где последнее сообщение старше `since`, — готов без запросов.
    Уведомления владельцу — как у загрузки истории: старт (если очередь большая), прогресс
    не чаще `cfg.notify_interval`, итог.
    """
    todo: list[ChatInfo] = []
    quiet = 0
    for d in dialogs:
        chat = d.chat
        if not _wanted(chat, excluded):
            continue
        if await repo.get_chat_mode(chat.id) is ChatMode.OFF:
            continue
        state = await repo.get_meta_state(chat.id)
        if state is not None and state.done:
            continue
        if state is None and d.last_date is not None and d.last_date < cfg.since:
            await repo.save_meta_state(chat.id, None, True, 0)
            quiet += 1
            continue
        todo.append(chat)
    if quiet:
        log.info("счётчики: без сообщений в окне, отмечено готовыми без запросов: %s", quiet)
    if not todo:
        return
    if len(todo) >= START_NOTIFY_MIN_CHATS:
        await notify.send(f"{PREFIX}: загрузка началась, чатов {len(todo)}")
    messages = finished = errors = 0
    last_notify = clock()
    for i, chat in enumerate(todo):
        if i:
            await sleep(cfg.chat_pause)
        try:
            messages += await meta_backfill_chat(source, repo, chat, cfg, sleep)
            finished += 1
        except Exception as e:
            log.warning("счётчики: chat_id=%s ошибка %s", chat.id, type(e).__name__)
            errors += 1
        now = clock()
        if i + 1 < len(todo) and now - last_notify >= cfg.notify_interval:
            last_notify = now
            await notify.send(f"{PREFIX}: готово {finished} из {len(todo)}, сообщений {messages}")
    log.info(
        "счётчики закончены: чатов %s из %s, сообщений %s, ошибок %s",
        finished,
        len(todo),
        messages,
        errors,
    )
    if len(todo) < START_NOTIFY_MIN_CHATS and not messages and not errors:
        return
    await notify.send(
        f"{PREFIX}: загрузка закончена, чатов {finished} из {len(todo)}, сообщений {messages},"
        f" ошибок {errors}"
    )
