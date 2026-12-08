"""Telethon: клиент, обработчики событий, история и список чатов.

Единственный модуль, который ходит в Telegram от аккаунта владельца. Только чтение:
iter_dialogs, iter_messages, get_participants, get_input_entity, get_me, GetDialogFiltersRequest
и события.
Запрещённые вызовы проверяет tests/test_readonly.py.

Тексты сообщений в логи не пишем: только chat_id, message_id, счётчики и типы ошибок.
"""

import asyncio
import logging
from collections import Counter
from collections.abc import Awaitable, Callable, Collection
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from typing import Any

from telethon import TelegramClient, events, utils
from telethon.errors import FloodWaitError, RPCError
from telethon.sessions import StringSession
from telethon.tl import types
from telethon.tl.functions.messages import GetDialogFiltersRequest

from diane.config import Settings
from diane.reader.mapping import chat_info, message_info, person_info
from diane.reader.service import ReaderService
from diane.reader.tracking import classify
from diane.reader.types import (
    ChatInfo,
    ChatKind,
    ChatMode,
    DialogInfo,
    FloodWait,
    MessageInfo,
    PersonInfo,
)

log = logging.getLogger(__name__)

Sleep = Callable[[float], Awaitable[None]]

DEFAULT_FLOODWAIT_MARGIN = 1.2
# Сколько раз подряд повторяем запрос размера одной группы после FloodWait.
SIZE_FLOODWAIT_RETRIES = 10
# Сколько раз подряд пробуем шаг старта (get_me, список чатов), если Telegram отвечает FloodWait.
START_ATTEMPTS = 5


class FolderReadError(RuntimeError):
    """Сбой чтения папки с безопасным названием этапа, без текста исходной ошибки."""

    def __init__(self, stage: str) -> None:
        self.stage = stage
        super().__init__(f"client folder: {stage}")


def new_client(settings: Settings, session: str) -> TelegramClient:
    """Клиент на строковой сессии. FloodWait Telethon не ждёт сам: ждём мы, с запасом."""
    if settings.telegram_api_id is None or settings.telegram_api_hash is None:
        raise RuntimeError("нет TELEGRAM_API_ID или TELEGRAM_API_HASH: make secrets")
    return TelegramClient(
        StringSession(session),
        settings.telegram_api_id,
        settings.telegram_api_hash.get_secret_value(),
        flood_sleep_threshold=0,
        device_model="Diane",
    )


def build_client(settings: Settings) -> TelegramClient:
    """Клиент на сессии из `telegram_session_file`. Файл пишет `python -m diane.login`."""
    return new_client(settings, settings.telegram_session_file.read_text().strip())


async def floodwait_wait(seconds: int, margin: float, sleep: Sleep) -> None:
    wait = seconds * margin + 5
    log.warning("FloodWait: %s с, ждём %.0f с", seconds, wait)
    await sleep(wait)


async def retry_floodwait[T](
    call: Callable[[], Awaitable[T]],
    margin: float,
    attempts: int = START_ATTEMPTS,
    sleep: Sleep = asyncio.sleep,
) -> T:
    """До `attempts` попыток; между ними на FloodWait — пауза `секунды × margin + 5`.

    FloodWait последней попытки уходит наверх без паузы: решает вызывающий.
    """
    for _ in range(attempts - 1):
        try:
            return await call()
        except FloodWaitError as e:
            await floodwait_wait(int(e.seconds), margin, sleep)
    return await call()


async def connect_with_floodwait(
    client: TelegramClient,
    margin: float,
    attempts: int = START_ATTEMPTS,
    sleep: Sleep = asyncio.sleep,
) -> None:
    """connect() с повтором после FloodWait, до `attempts` попыток.

    На строковой сессии connect() сам делает запросы (get_me, состояние обновлений),
    поэтому тоже ловит FloodWait. Перед повтором — disconnect(): второй connect()
    без него решит, что клиент уже подключён, и не запустит приём обновлений.
    FloodWait последней попытки уходит наверх без паузы: решает вызывающий.
    """
    for _ in range(attempts - 1):
        try:
            await client.connect()
            return
        except FloodWaitError as e:
            await client.disconnect()
            await floodwait_wait(int(e.seconds), margin, sleep)
    await client.connect()


async def with_floodwait[T](
    call: Callable[[], Awaitable[T]], margin: float, sleep: Sleep = asyncio.sleep
) -> T:
    """Вызов; на FloodWait — пауза `секунды × margin + 5` и один повтор."""
    return await retry_floodwait(call, margin, attempts=2, sleep=sleep)


def _size_unknown(entity: Any) -> bool:
    """Группа, у которой Telegram не прислал число участников."""
    is_group = isinstance(entity, types.Chat) or (
        isinstance(entity, types.Channel) and bool(entity.megagroup)
    )
    return is_group and entity.participants_count is None


async def group_size(client: TelegramClient, entity: Any) -> int | None:
    """Число участников через get_participants(limit=0). Нет доступа — None (чат будет off)."""
    try:
        result = await client.get_participants(entity, limit=0)
    except FloodWaitError:
        raise
    except RPCError as e:
        log.info(
            "размер группы неизвестен: chat_id=%s %s", utils.get_peer_id(entity), type(e).__name__
        )
        return None
    total = result.total
    return None if total is None else int(total)


def _person(sender: Any) -> PersonInfo | None:
    return person_info(sender) if isinstance(sender, types.User) else None


# --- живые события ---


async def handle_new_message(
    client: TelegramClient, service: ReaderService, self_id: int, event: Any
) -> None:
    chat_id: int = event.chat_id
    mode = await service.known_mode(chat_id)
    if mode is ChatMode.OFF:
        return  # чат не отслеживаем: в Telegram лишний раз не ходим
    entity = await event.get_chat()
    if not isinstance(entity, types.User | types.Chat | types.Channel):
        log.info("чат пропущен: chat_id=%s тип=%s", chat_id, type(entity).__name__)
        return
    participants = None
    if mode is None and _size_unknown(entity):
        participants = await group_size(client, entity)
    sender = await event.get_sender()
    await service.on_new_message(
        chat_info(entity, self_id, participants),
        _person(sender),
        message_info(event.message, chat_id),
    )


async def handle_edit(service: ReaderService, event: Any) -> None:
    msg = event.message
    edited_at: datetime | None = msg.edit_date
    if edited_at is None:
        # Реакции, кнопки, просмотры: Telegram шлёт их как правку, но текст не менялся.
        return
    chat_id: int = event.chat_id
    await service.on_edit(chat_id, message_info(msg, chat_id), edited_at)


async def handle_delete(service: ReaderService, event: Any) -> None:
    # chat_id = None для личных чатов и обычных групп: Telegram его не присылает
    await service.on_delete(list(event.deleted_ids), event.chat_id, datetime.now(UTC))


async def run_handler(
    call: Callable[[], Awaitable[None]],
    ids: str,
    margin: float,
    sleep: Sleep = asyncio.sleep,
) -> None:
    """Обработка события: FloodWait — пауза и один повтор; ошибки — в лог без текста.

    В лог идёт только тип исключения: в тексте ошибок базы бывают параметры запроса,
    то есть тексты сообщений.
    """
    try:
        await with_floodwait(call, margin, sleep)
    except FloodWaitError as e:
        log.warning("FloodWait повторно (%s с), событие пропущено: %s", e.seconds, ids)
    except Exception as e:
        log.error("ошибка обработки события: %s %s", ids, type(e).__name__)


def register_handlers(
    client: TelegramClient,
    service: ReaderService,
    self_id: int,
    *,
    floodwait_margin: float = DEFAULT_FLOODWAIT_MARGIN,
) -> None:
    """Подписка на новые, изменённые и удалённые сообщения. Только чтение."""

    async def on_new(event: Any) -> None:
        await run_handler(
            partial(handle_new_message, client, service, self_id, event),
            f"новое chat_id={event.chat_id} message_id={event.message.id}",
            floodwait_margin,
        )

    async def on_edit(event: Any) -> None:
        await run_handler(
            partial(handle_edit, service, event),
            f"правка chat_id={event.chat_id} message_id={event.message.id}",
            floodwait_margin,
        )

    async def on_delete(event: Any) -> None:
        await run_handler(
            partial(handle_delete, service, event),
            f"удаление chat_id={event.chat_id} получено={len(event.deleted_ids)}",
            floodwait_margin,
        )

    client.add_event_handler(on_new, events.NewMessage())
    client.add_event_handler(on_edit, events.MessageEdited())
    client.add_event_handler(on_delete, events.MessageDeleted())


# --- история и список чатов ---


class TelethonHistory:
    """Источник истории для загрузки (HistorySource из backfill.py)."""

    def __init__(self, client: TelegramClient, self_id: int) -> None:
        self._client = client
        self.self_id = self_id

    async def fetch(
        self, chat: ChatInfo, offset_id: int, limit: int
    ) -> list[tuple[MessageInfo, PersonInfo | None]]:
        """Сообщения старше `offset_id` (0 — с самого нового), от новых к старым.

        Пустой список — дальше сообщений нет. Служебные сообщения (вступил, сменил
        название) пропускаем; если пачка целиком из них, берём следующую, чтобы
        пустой ответ не значил «история кончилась» раньше времени.
        """
        try:
            # Ищем чат по marked id в кэше сущностей Telethon (в памяти). Кэш заполняет
            # list_chats (iter_dialogs): он идёт раньше в том же процессе.
            entity = await self._client.get_input_entity(chat.id)
            offset = offset_id
            while True:
                raw = [
                    m
                    async for m in self._client.iter_messages(entity, offset_id=offset, limit=limit)
                ]
                if not raw:
                    return []
                out = [
                    (message_info(m, chat.id), _person(m.sender))
                    for m in raw
                    if isinstance(m, types.Message)
                ]
                if out:
                    return out
                offset = int(raw[-1].id)
        except FloodWaitError as e:
            raise FloodWait(int(e.seconds)) from e

    async def fetch_newer(
        self, chat: ChatInfo, min_id: int, limit: int
    ) -> list[tuple[MessageInfo, PersonInfo | None]]:
        """Сообщения новее `min_id`, от старых к новым. Пустой список — новее нет.

        Служебные сообщения пропускаем, как в fetch: пачка из одних служебных — берём
        следующую.
        """
        try:
            entity = await self._client.get_input_entity(chat.id)
            after = min_id
            while True:
                raw = [
                    m
                    async for m in self._client.iter_messages(
                        entity, min_id=after, limit=limit, reverse=True
                    )
                ]
                if not raw:
                    return []
                out = [
                    (message_info(m, chat.id), _person(m.sender))
                    for m in raw
                    if isinstance(m, types.Message)
                ]
                if out:
                    return out
                after = max(int(m.id) for m in raw)
        except FloodWaitError as e:
            raise FloodWait(int(e.seconds)) from e


# GetDialogs упирается в FloodWait (~17–30 с) примерно после 500 диалогов. Если бросить
# ошибку, повтор начнёт список с первой страницы и снова упрётся в лимит — вечный цикл.
# Поэтому на время списка Telethon сам ждёт FloodWait до этого порога и продолжает с той
# же страницы. Ждёт ровно столько, сколько просит Telegram.
DIALOGS_FLOOD_SLEEP = 300


def _dialog_info(dialog: Any, chat: ChatInfo) -> DialogInfo:
    top = dialog.message
    date = dialog.date
    return DialogInfo(
        chat=chat,
        top_message_id=None if top is None else int(top.id),
        last_date=date if isinstance(date, datetime) else None,
    )


async def client_folder_chat_ids(
    client: TelegramClient,
    folder_name: str,
    *,
    margin: float = DEFAULT_FLOODWAIT_MARGIN,
    sleep: Sleep = asyncio.sleep,
) -> set[int]:
    """Id групп из папки, включая попавшие по её правилам. Личные чаты и каналы не входят."""

    async def read_folder() -> set[int]:
        try:
            response = await client(GetDialogFiltersRequest())
            filters = (
                response.filters if isinstance(response, types.messages.DialogFilters) else response
            )
        except FloodWaitError:
            raise
        except Exception as e:
            raise FolderReadError("filters_request") from e
        try:
            wanted = folder_name.strip().casefold()
            found = []
            for dialog_filter in filters:
                if not isinstance(dialog_filter, types.DialogFilter):
                    continue
                title = dialog_filter.title
                text = title if isinstance(title, str) else title.text
                if text.strip().casefold() == wanted:
                    found.append(dialog_filter)
        except (FloodWaitError, ValueError):
            raise
        except Exception as e:
            raise FolderReadError("filters_parse") from e
        if len(found) > 1:
            raise ValueError("несколько папок с одинаковым названием")
        if not found:
            return set()

        chat_ids: set[int] = set()
        try:
            async for dialog in client.iter_dialogs(folder=found[0].id):
                entity = dialog.entity
                if isinstance(entity, types.Chat) or (
                    isinstance(entity, types.Channel) and bool(entity.megagroup)
                ):
                    chat_ids.add(int(utils.get_peer_id(entity)))
        except FloodWaitError:
            raise
        except Exception as e:
            raise FolderReadError("dialogs") from e
        return chat_ids

    return await retry_floodwait(read_folder, margin, attempts=START_ATTEMPTS, sleep=sleep)


async def list_chats(
    client: TelegramClient,
    self_id: int,
    max_group_size: int,
    excluded: Collection[int] = frozenset(),
) -> list[DialogInfo]:
    """Все диалоги аккаунта, без запросов размера: размер группы — тот, что пришёл в диалоге.

    Неизвестные размеры узнаёт fill_group_sizes в фоне, до этого такие группы off.
    Для каждого диалога — id и дата последнего сообщения: по ним догружаем пропущенное
    за время простоя.
    """
    dialogs: list[DialogInfo] = []
    previous = client.flood_sleep_threshold
    # Порог общий для клиента. Живые обработчики к этому моменту уже подписаны и
    # работают параллельно со списком, поэтому их запросы (get_chat, размер группы) тоже
    # пережидают FloodWait до 300 с сами, без нашего запаса. Это допустимо: Telethon
    # спит внутри того обработчика, который упёрся в лимит; остальные события
    # обрабатываются параллельно (sequential_updates=False), а после списка порог снова 0.
    client.flood_sleep_threshold = DIALOGS_FLOOD_SLEEP
    try:
        async for dialog in client.iter_dialogs():
            entity = dialog.entity
            if not isinstance(entity, types.User | types.Chat | types.Channel):
                continue  # закрытые и удалённые чаты (ChatForbidden, ChannelForbidden)
            dialogs.append(_dialog_info(dialog, chat_info(entity, self_id, None)))
    finally:
        client.flood_sleep_threshold = previous
    modes = Counter(classify(d.chat, max_group_size, excluded) for d in dialogs)
    log.info(
        "диалогов: %s, full=%s, mentions=%s, off=%s",
        len(dialogs),
        modes[ChatMode.FULL],
        modes[ChatMode.MENTIONS],
        modes[ChatMode.OFF],
    )
    return dialogs


def _needs_size(chat: ChatInfo) -> bool:
    return chat.kind in (ChatKind.GROUP, ChatKind.SUPERGROUP) and chat.participants is None


def with_known_sizes(chats: list[ChatInfo], known: dict[int, int | None]) -> list[ChatInfo]:
    """Группам без размера ставит размер из базы, если он там есть."""
    out = []
    for chat in chats:
        size = known.get(chat.id)
        if _needs_size(chat) and size is not None:
            chat = replace(chat, participants=size)
        out.append(chat)
    return out


async def _request_size(
    client: TelegramClient, chat_id: int, margin: float, sleep: Sleep
) -> int | None:
    """Размер одной группы. FloodWait — пережидаем и повторяем, не больше 10 раз подряд."""
    floodwaits = 0
    while True:
        try:
            entity = await client.get_input_entity(chat_id)
            return await group_size(client, entity)
        except FloodWaitError as e:
            floodwaits += 1
            # Ждём и после последнего FloodWait: следующий чат иначе сразу упрётся в лимит.
            await floodwait_wait(int(e.seconds), margin, sleep)
            if floodwaits > SIZE_FLOODWAIT_RETRIES:
                log.warning(
                    "размер группы: chat_id=%s пропущен после %s FloodWait подряд",
                    chat_id,
                    floodwaits,
                )
                return None


async def fill_group_sizes(
    client: TelegramClient,
    service: ReaderService,
    chats: list[ChatInfo],
    known: dict[int, int | None],
    *,
    floodwait_margin: float,
    pause: float,
    sleep: Sleep = asyncio.sleep,
) -> list[ChatInfo]:
    """Узнаёт размеры групп без размера, по одной, с паузой `pause` между запросами.

    Размер из `known` (база) берём без запроса. Каждый узнанный размер сразу
    сохраняем через sync_chat: после перезапуска заново не спрашиваем. Каналы
    не трогаем. Возвращает все чаты в том же порядке.
    """
    out: list[ChatInfo] = []
    requested = found = 0
    for chat in chats:
        if not _needs_size(chat):
            out.append(chat)
            continue
        size = known.get(chat.id)
        if size is not None:
            out.append(replace(chat, participants=size))
            continue
        if requested:
            await sleep(pause)
        requested += 1
        try:
            size = await _request_size(client, chat.id, floodwait_margin, sleep)
            if size is not None:
                chat = replace(chat, participants=size)
                await service.sync_chat(chat)
                found += 1
        except Exception as e:
            log.warning("размер группы: chat_id=%s ошибка %s", chat.id, type(e).__name__)
        out.append(chat)
    log.info("размеры групп: запрошено %s, узнано %s", requested, found)
    return out
